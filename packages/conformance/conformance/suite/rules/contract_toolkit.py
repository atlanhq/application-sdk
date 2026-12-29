"""K-series rules — contract-toolkit conformance (BLDX-1479).

These rules flag app repos whose contract is still built on, or imports, one of
the legacy toolkit modules (``NativeApp.pkl``, ``NativeAppBundle.pkl``,
``Config.pkl``, ``Credential.pkl``, ``Renderers.pkl``) instead of the canonical
``App.pkl`` module introduced in contract-toolkit v0.10.0, and repos whose
toolkit dependency resolves below the 1.0.0 floor.

Background
----------
The contract-toolkit ships three contract base modules.  ``App.pkl`` (v0.10.0+)
is the single entry point that supersedes ``NativeApp.pkl`` (single-entrypoint)
and ``NativeAppBundle.pkl`` (multi-entrypoint bundle).  Toolkit 1.0.0 removed
the legacy modules and ``emitEntrypoints`` (FND-5564): on 1.0.0 or later a
contract built on one fails ``pkl eval`` with a cannot-find-module error.

When renovate bumps the toolkit version and regenerates, contracts that still
amend the legacy modules silently break or emit stale artifacts.  Faizan Shaik
observed (2026-06-23 Slack thread) that "way too many apps currently use
``flatManifestArg = true`` argument and many outdated APIs."

K001 catches the wrong *base module*; K002 catches an *import* of a legacy
module.  K002 no longer reports the NativeApp-only properties
(``flatManifestArgs``, ``manifestMetadataArgs``, ``workflowTypeOverride``): on
``App.pkl`` they fail ``pkl eval`` on their own, and on a legacy base K001
already fires (FND-5567).  K035 is the floor that keeps a repo from staying on,
or dropping back to, a 0.x toolkit where those modules still evaluate.

Generated-artifact freshness (BLDX-1414)
----------------------------------------
K003/K004/K005 guard the *outputs* of ``pkl eval`` rather than the ``.pkl``
source: they catch an app whose committed generated artifacts (``atlan.yaml``,
``app/generated/**``) have drifted from what regenerating today would produce.
These are deterministic *proxy* signals — a stale lock (K003), a missing output
(K004), or a stripped provenance banner (K005). They cannot prove full content
freshness (a hand-edit that keeps the banner is invisible to a static scanner);
that guarantee belongs to the CI regenerate-and-diff freshness gate. All three
are APP-scoped and no-op on any repo without a ``contract/`` directory. K003 is
BLOCK — a pin that disagrees with its lock means the committed artifacts were
generated from a toolkit version the contract no longer claims, which is the
route the K009/K011 customer-facing breakages travel; K004 and K005 stay WARN as
hygiene proxies.

Manifest-vs-contract field validation (BLDX-1527)
--------------------------------------------------
K006 closes a different structural gap: ``App.pkl``'s pipeline nodes (e.g.
``PublishNode``) unconditionally wire a downstream node's args to the
entrypoint's runtime output via a JSONPath such as
``$.extract.outputs.publish_state_prefix``. Pkl compiles this before any
Python runs and has zero visibility into the app's ``Output`` model; the B005
contract-ledger checker only knows a field "was tracked and disappeared," with
no knowledge of the manifest's JSONPath requirements. An app can silently
delete a field the manifest depends on and nothing static catches it — only a
rarely-run, non-deterministic full-DAG e2e does (the incident that motivated
this rule: ``OpenAPIConnectorOutput`` lost ``publish_state_prefix`` /
``current_state_prefix`` in a cleanup PR and went undetected for ~12 days).
K006 cross-references every ``$.extract.outputs.<field>`` reference in the
committed ``app/generated/**/manifest.json`` against the entrypoint's Python
``Output`` contract, resolved across its full inheritance chain (so a field
supplied by an SDK mixin such as ``PublishInputMixin`` counts as declared).
WARN and APP-scoped; no-op on any repo without ``app/generated/``.

Release-readiness guards (CONNECT release-pipeline)
---------------------------------------------------
K011/K012 guard the two pieces of contract-toolkit setup the marketplace
publish pipeline depends on but that no other check enforced — each has
silently broken a real semver release:

* K011 — the generated ``atlan.yaml`` must carry a top-level ``app_id``. It
  maps the app to its Global Marketplace record; the release publish step
  (``build-and-publish-app.yaml`` → ``.github/scripts/parse_atlan_yaml.py``)
  POSTs it to the GM, and an empty value makes the GM return 404, so the
  release is cut but never appears in the marketplace. This regressed when an
  app's ``atlan.yaml`` became fully pkl-generated and the ``app_id`` — which
  had been hand-carried in the file — was dropped because the pkl ``metadata``
  block never declared it.
* K012 — ``pyproject.toml`` must define a ``generate`` poe task: the one local
  command that writes what CI regenerates.  Certify ran the task when this rule
  was added, and a missing one aborted the publish; it now regenerates through
  the SDK's own function (FND-4244), so a missing task shows up as generated
  files that don't match CI's.  K036 checks what the task runs.

Both are BLOCK-tier: a K011 violation silently keeps the app from ever reaching
the marketplace, and either one is cheaper to fix in the PR that introduces it
than at release time.

Scope
-----
``APP`` only: consumer apps have a ``contract/`` directory; the SDK itself does
not.  Both rules no-op on the SDK repo (same guard as P016/P025 — the runner
auto-detects scope from ``[project].name`` in ``pyproject.toml``).

Suppression
-----------
Both rules are BLOCK-tier (FND-5561; promoted from WARN once the fleet was on
``App.pkl``) and a finding can be suppressed with a pkl-style directive:

    // conformance: ignore[K001] intentional: phased migration tracked in BLDX-XXXX

The ``//`` prefix is pkl's line comment syntax.  The directive grammar mirrors the
Python ``# conformance: ignore[...]`` form: the rule-id list is optional (omitting
it suppresses any rule on that line), and justification text is mandatory.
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
        id="K001",
        canonical_reference=(
            "atlan-metabase-app contract/app.pkl — `amends "
            '"@app-contract-toolkit/App.pkl"`, with a header comment recording that '
            "toolkit 0.10.0 consolidated NativeApp.pkl into App.pkl. All three reference "
            "apps amend App.pkl; none of their contracts amends NativeApp.pkl or "
            "NativeAppBundle.pkl."
        ),
        fix_locus=FixLocus.CONTRACT,
        scope=RuleScope.APP,
        name="ContractAmendsLegacyModule",
        tier=EnforcementTier.BLOCK,
        category="contract-toolkit",
        autofixable=False,
        since="0.9.0",
        orthogonal_gate="pkl-eval",
        rationale=(
            "App.pkl (contract-toolkit v0.10.0+) is the canonical single entry "
            "point that supersedes NativeApp.pkl (single-entrypoint) and "
            "NativeAppBundle.pkl (multi-entrypoint bundle).  These modules no "
            "longer exist in toolkit >=1.0.0 (FND-5564): a contract built on one "
            "fails pkl eval with a cannot-find-module error, so it cannot "
            "regenerate atlan.yaml or manifest.json at all.  On a 0.x toolkit "
            "the contract still evaluates, but it is cut off from every toolkit "
            "release after 1.0.0 and the K035 floor fails it.  Moving the "
            "contract to App.pkl is the only fix (BLDX-1479, FND-5567). "
            "BLOCK, because contract-toolkit 1.0.0 deleted these modules "
            "(FND-5561): a contract still built on one stops evaluating, so "
            "the app can no longer regenerate its artifacts or release. "
            "Promoted once the fleet census showed every active app on App.pkl "
            "or with a migration in flight; a pull-request or merge-queue run "
            "compares with its base and excuses inherited findings, so the "
            "block is aimed at a change that adds a legacy contract back. "
            "A justified inline suppression still clears a finding. "
            "Customer impact: an app whose contract no longer evaluates cannot "
            "ship a fix or a release, so the customer waits on a toolkit "
            "migration before any change reaches the tenant."
        ),
        short_description=(
            "Contract is built on a toolkit module that no longer exists in "
            "toolkit >=1.0.0 (NativeApp.pkl, NativeAppBundle.pkl, Config.pkl, "
            "Credential.pkl, Renderers.pkl) — move the contract to App.pkl"
        ),
        full_description=(
            "A contract file builds on one of the five legacy toolkit modules "
            "(``NativeApp.pkl``, ``NativeAppBundle.pkl``, ``Config.pkl``, "
            "``Credential.pkl``, ``Renderers.pkl``) instead of the canonical "
            "``App.pkl``.  Every shape is reported (FND-5546):\n"
            "\n"
            '* ``amends "@app-contract-toolkit/NativeApp.pkl"`` or the '
            '``amends "package://…/app-contract-toolkit@<v>#/NativeApp.pkl"`` '
            "URI form;\n"
            '* ``extends "…/<legacy>.pkl"``;\n'
            '* ``import "…/NativeApp.pkl" as X`` followed by ``(X) { … }`` or '
            "``new X { … }`` — each such object body is one finding (the import "
            "line itself is K002).\n"
            "\n"
            "Files scanned: ``contract/**/*.pkl`` plus every ``.pkl`` file under "
            "any directory whose ``PklProject`` depends on the toolkit, wherever "
            "it sits in the repo.  ``generated/`` directories are skipped.  "
            "A ``Credential.pkl`` base is replaced by App.pkl's "
            "``additionalCredentialConfigs`` rather than a new base.\n"
            "\n"
            "``App.pkl`` (contract-toolkit v0.10.0+) is the single entry point "
            "for all Atlan native apps — both single-entrypoint and "
            "multi-entrypoint (bundle) contracts.  The legacy modules no longer "
            "exist in toolkit >=1.0.0: on 1.0.0 or later a contract built on one "
            "fails ``pkl eval`` with a cannot-find-module error, and a repo still "
            "on 0.x is below the K035 floor.  Move the contract to ``App.pkl``.\n"
            "\n"
            "**Migration steps:**\n"
            "\n"
            "1. Change the ``amends`` line to "
            '``amends "@app-contract-toolkit/App.pkl"``.\n'
            "\n"
            "2. Resolve ``workflowType``.  NativeApp.pkl paired a PascalCase "
            "``workflowType`` with an optional ``workflowTypeOverride`` and "
            "applied automatic kebab-casing.  App.pkl takes a **verbatim** "
            "string — set it to the exact string the legacy contract would have "
            "emitted (apply PascalCase→kebab-case manually if needed), then drop "
            "``workflowTypeOverride``.  Omit ``workflowType`` entirely when it "
            "would equal the ``name`` field (App.pkl defaults to kebab-casing "
            "``name``).\n"
            "\n"
            "3. Make ``connector`` nullable if it is a utility app with no "
            "connector type (NativeApp.pkl required ``connector``; App.pkl allows "
            "``null``).\n"
            "\n"
            "4. For ``NativeAppBundle.pkl`` migrations: move each per-entrypoint "
            "contract into App.pkl's typed ``entrypoints`` block.  Each child "
            "contract file that also amends ``NativeApp.pkl`` will produce its "
            "own K001 finding and must be migrated separately.\n"
            "\n"
            "5. Run ``pkl eval -m . contract/app.pkl`` (or ``uv run poe "
            "generate``) to regenerate ``app/generated/**`` and ``atlan.yaml``.  "
            "Never hand-edit generated artifacts — K004/K005 and the "
            "generated-artifact freshness gate catch staleness.\n"
            "\n"
            "**Suppress** with ``// conformance: ignore[K001] <reason>`` on the "
            "line the finding is reported on — the ``amends`` / ``extends`` "
            "line, or for the import form the ``(X) {`` / ``new X {`` "
            "object-expression line — or the comment-only line directly above "
            "it, when a deliberate delay is justified (e.g. phased migration "
            "tracked in a follow-on ticket).  The ``import`` line itself is a "
            "K002 finding and takes a ``K002`` directive.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.GUIDE,
            target="programs/areas/contract-toolkit.prose.md",
        ),
    ),
    RuleDefinition(
        id="K002",
        canonical_reference=(
            "atlan-openapi-app contract/app.pkl — the whole pkl surface the scanner "
            "reads, and it emits nothing: no `Config.pkl`, `Credential.pkl` or "
            "`Renderers.pkl` import. The `Connectors.pkl` import "
            "it does keep carries no suppression and needs none — the scanner excludes "
            "that module by design (App.pkl imports it internally and types `connector` "
            "as `Connectors.Type` without re-exporting the constants, so every current "
            "toolkit example still imports it)."
        ),
        terminal_state=(
            "`Connectors.pkl` is a detector-level exemption — no directive is needed or "
            "licensed. A justified inline `// conformance: ignore[K002] <reason>` IS the "
            "correct end state only for a match the scanner actually emits: an import of "
            "`Config.pkl`, `Credential.pkl`, `Renderers.pkl`, `NativeApp.pkl` or "
            "`NativeAppBundle.pkl` in a repo still on a 0.x toolkit under a tracked "
            "migration, where the reason records the `pkl eval` that PROVED App.pkl "
            "does not supply those symbols, or a scanner false positive. On toolkit "
            ">=1.0.0 no directive is a terminal state: the module no longer exists, "
            "so `pkl eval` fails whatever the directive says. A directive that only "
            "states the import is still needed is unremediated — migrate the import."
        ),
        fix_locus=FixLocus.CONTRACT,
        scope=RuleScope.APP,
        name="LegacyContractApi",
        tier=EnforcementTier.BLOCK,
        category="contract-toolkit",
        autofixable=False,
        since="0.9.0",
        orthogonal_gate="pkl-eval",
        rationale=(
            "An import of Config.pkl/Credential.pkl/Renderers.pkl (Argo-era "
            "modules App.pkl does not use) or of the NativeApp.pkl/"
            "NativeAppBundle.pkl bases names a module that no longer exists in "
            "toolkit >=1.0.0 (FND-5564): on 1.0.0 or later the import fails pkl "
            "eval with a cannot-find-module error, and on a 0.x toolkit it marks "
            "a migration to App.pkl that is not finished (BLDX-1479).  The "
            "NativeApp-only properties (flatManifestArgs, manifestMetadataArgs, "
            "workflowTypeOverride) are no longer reported: on App.pkl they fail "
            "pkl eval on their own, and on a legacy base K001 already reports "
            "the base (FND-5567). "
            "BLOCK, because contract-toolkit 1.0.0 deleted these modules "
            "(FND-5561): a contract still built on one stops evaluating, so "
            "the app can no longer regenerate its artifacts or release. "
            "Promoted once the fleet census showed every active app on App.pkl "
            "or with a migration in flight; a pull-request or merge-queue run "
            "compares with its base and excuses inherited findings, so the "
            "block is aimed at a change that adds a legacy contract back. "
            "A justified inline suppression still clears a finding. "
            "Customer impact: an app whose contract no longer evaluates cannot "
            "ship a fix or a release, so the customer waits on a toolkit "
            "migration before any change reaches the tenant."
        ),
        short_description=(
            "Contract imports a toolkit module that no longer exists in toolkit "
            ">=1.0.0 (Config.pkl, Credential.pkl, Renderers.pkl, NativeApp.pkl, "
            "NativeAppBundle.pkl) — remove the import and use App.pkl"
        ),
        full_description=(
            "A contract file (``contract/**/*.pkl``, or any ``.pkl`` file in a "
            "directory whose ``PklProject`` depends on the toolkit) imports a "
            "toolkit module that no longer exists in toolkit >=1.0.0.  On 1.0.0 "
            "or later the import fails ``pkl eval`` with a cannot-find-module "
            "error; on a 0.x toolkit (below the K035 floor) it marks an "
            "unfinished move to ``App.pkl``:\n"
            "\n"
            '* ``import "…Config.pkl"`` — Config.pkl provides widget types '
            "for NativeApp.pkl.  App.pkl re-exports all widget types as "
            "typealiases (``TextInput``, ``UIConfig``, etc.) — remove the "
            "import and switch ``Config.UIConfig`` → ``UIConfig``, "
            "``Config.TextInput`` → ``TextInput``, etc.\n"
            "\n"
            '* ``import "…Credential.pkl"`` and ``import "…Renderers.pkl"`` '
            "(Argo-era modules) — no longer used by App.pkl; remove both.\n"
            "\n"
            '* ``import "…NativeApp.pkl"`` / ``import "…NativeAppBundle.pkl"`` '
            "(with or without ``as X``) — the import that lets a file build "
            "entrypoint contracts as ``(X) { … }`` on the legacy base.  Each such "
            "object body is a separate K001 finding; move those contracts into "
            "App.pkl's typed ``entrypoints`` block and remove the import.\n"
            "\n"
            'Note: ``import "…Connectors.pkl"`` is **not** flagged — the '
            "Connectors registry is still imported explicitly by App.pkl "
            "consumers (App.pkl imports it internally and types ``connector`` as "
            "``Connectors.Type`` but does not re-export the constants), so the "
            "import is required, not legacy.\n"
            "\n"
            "Note: a contract that **amends** ``Credential.pkl`` (a "
            "credential-config sub-contract, reported by K001 on its amends "
            'line) is **not** flagged again for its ``import "…Config.pkl"`` '
            "line.  "
            "Credential.pkl uses ``Config.*`` internally but, unlike App.pkl, "
            "does not re-export the widget types as unqualified typealiases, so "
            "such a contract genuinely needs the import for ``pkl eval`` to "
            "resolve ``Config.TextInput`` etc. — flagging it would be a false "
            "positive.  The exemption covers ``Config.pkl`` only: a credential "
            'contract carrying ``import "…Renderers.pkl"`` or '
            '``import "…Credential.pkl"`` is still legacy and still fires.\n'
            "\n"
            "NativeApp-only properties (``flatManifestArgs``, "
            "``manifestMetadataArgs``, ``workflowTypeOverride``) are no longer "
            "reported (FND-5567): on ``App.pkl`` they fail ``pkl eval`` "
            "themselves, and on a legacy base K001 reports the base.  The K001 "
            "migration steps say how to resolve them.\n"
            "\n"
            "**Note:** if the contract also has a K001 finding (still amending a "
            "legacy module), address K001 first — the import usually goes with "
            "the base.\n"
            "\n"
            "After editing, run ``pkl eval -m . contract/app.pkl`` (or "
            "``uv run poe generate``) to regenerate ``app/generated/**`` and "
            "``atlan.yaml``.  Never hand-edit generated artifacts — K004/K005 "
            "and the generated-artifact freshness gate catch staleness.\n"
            "\n"
            "**Scanner limitation:** comment stripping is string-aware (a "
            "``//`` inside a ``package://`` URI is code), but import matching "
            "is line-based.  Use ``// conformance: ignore[K002] <reason>`` to "
            "suppress a false positive.\n"
            "\n"
            "**Suppress** with ``// conformance: ignore[K002] <reason>`` on "
            "the violating line or the comment-only line directly above it.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.GUIDE,
            target="programs/areas/contract-toolkit.prose.md",
        ),
    ),
    RuleDefinition(
        id="K003",
        canonical_reference=(
            "atlan-mysql-app contract/PklProject — one pinned dependency, "
            "`app-contract-toolkit@0.26.0`, and contract/PklProject.deps.json records "
            "the same `@0.26.0` under resolvedDependencies with its sha256. The pin "
            "and the resolved lock are regenerated together by `pkl project resolve`; "
            "editing one alone is what produces the drift."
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
        scope=RuleScope.APP,
        name="ContractLockDrift",
        tier=EnforcementTier.BLOCK,
        category="contract-toolkit",
        autofixable=True,
        since="0.9.0",
        orthogonal_gate="pkl-eval",
        rationale=(
            "contract/PklProject pins each pkl dependency (e.g. app-contract-toolkit) "
            "at an exact @<version>; contract/PklProject.deps.json is the resolved "
            "lock that records the version pkl actually fetched, with its checksum.  "
            "When someone bumps the pin in PklProject but does not re-resolve, the "
            "lock stays behind: pkl eval regenerates from the OLD toolkit, so the "
            "committed generated artifacts silently reflect a version the contract no "
            "longer claims.  The self-hosted Renovate runner keeps these two in sync "
            "on bot bumps (regenerating the lock and artifacts in the same PR via "
            "postUpgradeTasks), but a manual pin edit bypasses it entirely.  Comparing "
            "the two files is a pure, deterministic text check that needs no pkl "
            "toolchain, so it catches the drift the moment it lands (BLDX-1414). "
            "Customer impact: the artifacts the customer installs were generated from "
            "a toolkit version the contract no longer claims, so the manifest, "
            "contract and marketplace record they receive can each be a version behind "
            "what was reviewed — this is the gap the K009 and K011 breakages reach "
            "customers through, and it hides them by making the committed artifacts "
            "look freshly generated."
        ),
        short_description=(
            "contract/PklProject pin does not match the resolved version in "
            "PklProject.deps.json — re-resolve the lock"
        ),
        full_description=(
            "A dependency pinned in ``contract/PklProject`` resolves to a "
            "different version in ``contract/PklProject.deps.json`` (or the lock "
            "file is missing / does not contain the dependency at all).  The lock "
            "is stale relative to the pin.\n"
            "\n"
            "``pkl eval`` generates ``app/generated/**`` and ``atlan.yaml`` from "
            "whatever the lock resolves to — so a stale lock means the committed "
            "artifacts were generated from a toolkit version the contract no longer "
            "pins.  A bump to the ``@<version>`` in ``PklProject`` must be paired "
            "with a re-resolve.\n"
            "\n"
            "**Fix:** re-resolve the Pkl project so the lock matches the pin, then "
            "regenerate:\n"
            "\n"
            "    pkl project resolve   # rewrites contract/PklProject.deps.json\n"
            "    pkl eval -m . contract/app.pkl   # regenerates the artifacts\n"
            "\n"
            "On a ``renovate/**`` branch the self-hosted Renovate runner does this "
            "automatically in the same PR (via postUpgradeTasks); on a manual bump "
            "run the commands above (or ``uv run poe generate`` where the app "
            "defines it).\n"
            "\n"
            "The version match is prefix-aware: a broad pin such as ``@0`` is "
            "satisfied by any resolved ``0.y.z`` and is never flagged — only a "
            "fully-specified pin (``@0.16.0``) that disagrees with the lock, or a "
            "lock that lacks the dependency, is a finding.\n"
            "\n"
            "**Suppress** with ``// conformance: ignore[K003] <reason>`` on the "
            "``uri`` line in ``contract/PklProject`` (or the comment-only line "
            "directly above it) when a deliberate lag is justified.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/contract-toolkit.prose.md",
        ),
    ),
    RuleDefinition(
        id="K004",
        canonical_reference=(
            "atlan-metabase-app atlan.yaml at the repo root plus "
            "app/generated/_input.py and app/generated/manifest.json, the three "
            "outputs K004 checks. A contract/app.pkl with any of those missing means the repo's own "
            "generate task has not run since the contract last changed."
        ),
        fix_locus=FixLocus.CONTRACT,
        scope=RuleScope.APP,
        name="MissingGeneratedArtifact",
        tier=EnforcementTier.WARN,
        category="contract-toolkit",
        autofixable=True,
        since="0.9.0",
        orthogonal_gate="pkl-eval",
        rationale=(
            "An app that defines contract/app.pkl commits the pkl eval outputs "
            "(atlan.yaml, manifest.json, _input.py) so that deployment and CI "
            "consume them without a pkl toolchain.  When one of those outputs is "
            "absent while the contract exists, the app was never generated (or the "
            "artifact was deleted): the platform reads a manifest that does not "
            "exist, and the app fails to deploy or register.  File existence is a "
            "fully deterministic check that needs no pkl (BLDX-1414).  The two "
            "app/generated artifacts are resolved against BOTH layouts — the "
            "single-entrypoint app/generated/ path and a bundle's per-entrypoint "
            "app/generated/<entrypoint>/ path — because hard-coding the "
            "single-entrypoint prefix made the rule unsatisfiable on every bundle: "
            "the finding named a path the contract never emits, and its remedy "
            "(regenerate and commit) could not clear it.  For the same reason a "
            'single-entrypoint system app (type = "system") with no uiConfig is '
            "not required to carry manifest.json: App.pkl emits it only when "
            "uiConfig is set, so the remedy could never produce one."
        ),
        short_description=(
            "contract/app.pkl exists but an expected generated artifact "
            "(atlan.yaml / manifest.json / _input.py) is missing — regenerate"
        ),
        full_description=(
            "The app defines ``contract/app.pkl`` but one or more of the "
            "artifacts ``pkl eval`` is expected to produce is absent:\n"
            "\n"
            "* ``atlan.yaml``\n"
            "* ``manifest.json``\n"
            "* ``_input.py``\n"
            "\n"
            "These are the outputs the deployment pipeline and the SDK read at "
            "runtime; a missing one means the contract was never generated (or an "
            "output was deleted).\n"
            "\n"
            "**Both contract layouts satisfy this rule.**  A single-entrypoint "
            "contract emits ``manifest.json`` and ``_input.py`` at "
            "``app/generated/``; a contract declaring an ``entrypoints`` block (a "
            "multi-entrypoint bundle) emits one copy per entrypoint at "
            "``app/generated/<entrypoint>/`` and nothing at the top level.  The "
            "check requires the path the contract actually declares: a non-bundle "
            "must carry the top-level file (a same-named file in a subdirectory "
            "does not count), and a bundle must carry a copy under *every* "
            "declared entrypoint (one generated copy does not cover the rest).  "
            "``atlan.yaml`` stays in scope for both — a bundle root emits it "
            "too.\n"
            "\n"
            "**Hyphenated entrypoints.**  A kebab-case directory is not a Python "
            "package, so the toolkit writes a bundle entrypoint's ``_input.py`` to "
            "``app/generated/<entrypoint_snake>/`` (``usage-stats`` → "
            "``usage_stats``) and keeps ``manifest.json`` under the wire name.  "
            "An older toolkit wrote ``_input.py`` under the wire name too; either "
            "location satisfies the rule.\n"
            "\n"
            "**System apps.**  A single-entrypoint contract with "
            '``type = "system"`` and no ``uiConfig`` emits no '
            "``manifest.json`` — App.pkl writes it only when ``uiConfig`` is set, "
            "and a system app's callers declare its DAG node instead.  The rule "
            "does not require one there.  ``atlan.yaml`` and ``_input.py`` stay "
            "required, so a system app that was never generated still fires.  A "
            "system app that *does* declare a ``uiConfig`` emits a manifest and is "
            "checked like any other single-entrypoint app.  A system app with no "
            "``uiConfig`` generates ``_input.py`` only from a non-empty ``inputs`` "
            "block, so when it declares none the finding says to declare them "
            "rather than to regenerate.\n"
            "\n"
            '**HTTP-only apps.**  A contract declaring ``runtime = "handler"`` '
            "runs no workflows: App.pkl refuses ``uiConfig``, ``inputs`` and "
            "``entrypoints`` on it, so it emits neither ``manifest.json`` nor "
            "``_input.py``, and the rule requires only ``atlan.yaml``.  The "
            "exemption rests on that explicit declaration, never on what a "
            "contract leaves out: omitting ``inputs`` can't tell an app that has "
            "none from one that never declared them.\n"
            "\n"
            "Unlike K010, which exempts bundles outright, this rule checks the "
            "declared layout so its coverage is preserved: a bundle that was never "
            "generated has no per-entrypoint copy either, and still fires.\n"
            "\n"
            "**Fix:** regenerate from the contract —\n"
            "\n"
            "    pkl eval -m . contract/app.pkl\n"
            "\n"
            "(or ``uv run poe generate`` where the app defines it) and commit the "
            "result.\n"
            "\n"
            "**Suppress** with ``// conformance: ignore[K004] <reason>`` on the "
            "``amends`` line of ``contract/app.pkl`` when an output is legitimately "
            "not produced for this app.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/contract-toolkit.prose.md",
        ),
    ),
    RuleDefinition(
        id="K005",
        canonical_reference=(
            "atlan-metabase-app app/generated/_input.py — the file opens with the "
            "`# AUTO-GENERATED from contract/app.pkl — DO NOT EDIT MANUALLY.` banner. The "
            "repo-root atlan.yaml carries the same banner. A stripped banner is "
            "the fingerprint of a hand edit that the next regeneration will erase."
        ),
        fix_locus=FixLocus.CONTRACT,
        scope=RuleScope.APP,
        name="GeneratedArtifactBannerStripped",
        tier=EnforcementTier.WARN,
        category="contract-toolkit",
        autofixable=False,
        since="0.9.0",
        orthogonal_gate="pkl-eval",
        rationale=(
            "Every text artifact the contract toolkit emits carries a provenance "
            "banner in its first lines — 'AUTO-GENERATED from contract/app.pkl — DO "
            "NOT EDIT MANUALLY' (or the '… via contract-toolkit. DO NOT EDIT' "
            "variant).  A generated file that is MISSING that banner has almost "
            "always been hand-authored or hand-edited in place, which means it will "
            "silently diverge from the contract on the next regeneration.  This is a "
            "heuristic proxy, not a proof: a hand-edit that preserves the banner is "
            "invisible to a static scanner (only the CI regenerate-and-diff gate "
            "catches that).  Because a deliberately hand-maintained app legitimately "
            "strips the now-untrue banner, K005 stays WARN and is suppressed per file "
            "rather than ever graduating to BLOCK (BLDX-1414)."
        ),
        short_description=(
            "A generated text artifact (atlan.yaml / app/generated/*.py) is missing "
            "its AUTO-GENERATED provenance banner — likely hand-edited"
        ),
        full_description=(
            "A file the contract toolkit is expected to generate "
            "(``atlan.yaml``, ``app.yaml``, or a ``.py`` file under "
            "``app/generated/`` other than ``__init__.py``) does not carry the "
            "provenance banner the toolkit stamps into the first lines of every "
            "output it writes:\n"
            "\n"
            "    # AUTO-GENERATED from contract/app.pkl — DO NOT EDIT MANUALLY.\n"
            "\n"
            "(or the ``# Generated from contract/app.pkl via contract-toolkit. DO "
            "NOT EDIT.`` variant).  A missing banner means the file was authored or "
            "edited by hand and will diverge from the contract the next time "
            "``pkl eval`` runs.\n"
            "\n"
            "``.json`` artifacts (``manifest.json`` etc.) are exempt — JSON has no "
            "comment syntax to carry a banner — as is the empty "
            "``app/generated/__init__.py``.\n"
            "\n"
            "**Fix:** regenerate from the contract (``pkl eval -m . "
            "contract/app.pkl``) so the file is re-emitted with its banner.\n"
            "\n"
            "**Limitation:** this rule cannot see content-level hand-edits that "
            "leave the banner intact; the CI generated-artifact freshness gate "
            "(regenerate-and-diff) is the check that proves full freshness.\n"
            "\n"
            "**Suppress** with ``# conformance: ignore[K005] <reason>`` on the "
            "first line of the file (or the line above it) for an app that "
            "deliberately hand-maintains this artifact.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.GUIDE,
            target="programs/areas/contract-toolkit.prose.md",
        ),
    ),
    RuleDefinition(
        id="K006",
        canonical_reference=(
            "atlan-openapi-app app/generated/manifest.json — the publish node's "
            "$.extract.outputs refs (connection_qualified_name, transformed_data_prefix, "
            "publish_state_prefix, current_state_prefix, assertion_only_enabled) each "
            "resolve to a field on `OpenAPIConnectorOutput(PublishInputMixin, Output)` in "
            "app/contracts.py, the Output of `run()` in app/connector.py. The manifest is what the platform reads to wire the DAG, so a field "
            "only one side knows about is a hand-off that never happens."
        ),
        fix_locus=FixLocus.CONTRACT,
        scope=RuleScope.APP,
        name="ManifestContractFieldMismatch",
        tier=EnforcementTier.WARN,
        category="contract-toolkit",
        autofixable=True,
        since="0.13.0",
        orthogonal_gate="tests",
        rationale=(
            "App.pkl's pipeline nodes (e.g. PublishNode) unconditionally wire a "
            "downstream node's args to the entrypoint's runtime output via a "
            "JSONPath such as $.extract.outputs.publish_state_prefix. Pkl compiles "
            "this before any Python runs and has zero visibility into the app's "
            "Output model; the B005 contract-ledger checker only knows a field 'was "
            "tracked and disappeared,' with no knowledge of the manifest's JSONPath "
            "requirements. An app can therefore silently delete a field the manifest "
            "depends on, and nothing static catches it — only a rarely-run, "
            "non-deterministic full-DAG e2e run against a real Automation Engine "
            "does. This is exactly what happened when OpenAPIConnectorOutput lost "
            "publish_state_prefix and current_state_prefix in an unrelated "
            "conformance-cleanup PR and went undetected for about 12 days (BLDX-1527). "
            "K006 closes the loop with a structural manifest-vs-contract diff, "
            "computed once both artifacts exist, without either layer needing "
            "visibility into the other's language."
        ),
        short_description=(
            "app/generated/**/manifest.json references an "
            "$.extract.outputs.<field> the entrypoint's Output contract "
            "does not declare"
        ),
        full_description=(
            "A ``$.extract.outputs.<field>`` JSONPath reference in a committed "
            "``app/generated/**/manifest.json`` DAG node's ``inputs.args`` names a "
            "field that the corresponding entrypoint's Python ``Output`` contract "
            "does not declare — not directly, and not via any inherited base class "
            "or SDK mixin.\n"
            "\n"
            "The Automation Engine resolves this JSONPath at runtime against the "
            "object the entrypoint's workflow actually returned. A missing field "
            "means the reference never resolves, and the dependent pipeline step "
            "(most commonly the default ``publish`` step) fails at runtime with an "
            "unresolved-JSONPath error — the one signal that would have caught this "
            "is a rarely-run, opt-in-labeled, non-deterministic full-DAG e2e test.\n"
            "\n"
            "**Fix:** declare the missing field(s) on the entrypoint's ``Output`` "
            "model, or mix in the SDK contract base that already supplies them. For "
            "the publish-state fields specifically "
            "(``connection_qualified_name``, ``transformed_data_prefix``, "
            "``publish_state_prefix``, ``current_state_prefix``), mix in "
            "``application_sdk.contracts.base.PublishInputMixin`` rather than "
            "hand-declaring each field — it also derives the values correctly from "
            "``connection_qualified_name``.\n"
            "\n"
            "**Never hand-edit** ``app/generated/manifest.json`` to work around a "
            "finding — it is a ``pkl eval`` output (K004/K005 and the generated-"
            "artifact freshness gate catch a hand-edited manifest). If the "
            "referenced field is genuinely not needed (e.g. the pipeline step that "
            "consumes it should not be enabled), remove or reconfigure that step in "
            "``contract/app.pkl`` and re-run ``pkl eval -m . contract/app.pkl`` "
            "instead.\n"
            "\n"
            "**Suppress** with ``# conformance: ignore[K006] <reason>`` on the "
            "``Output`` class definition (or the comment-only line directly above "
            "it) when a mismatch is understood and deliberately deferred.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/contract-toolkit.prose.md",
        ),
    ),
    RuleDefinition(
        id="K007",
        canonical_reference=(
            "atlan-metabase-app contract/PklProject.deps.json — resolves the "
            "`app-contract-toolkit` pin in contract/PklProject to the latest version "
            "data/toolkit_baseline.json records, which is the comparison K007 makes. "
            "Renovate opens the bump; the fix is to take it and re-run the repo's generate "
            "task, not to edit the pin alone."
        ),
        fix_locus=FixLocus.CONTRACT,
        scope=RuleScope.APP,
        name="ToolkitVersionOutdated",
        tier=EnforcementTier.WARN,
        category="contract-toolkit",
        # Not the remediation lane's: the self-hosted Renovate runner opens the
        # toolkit bump and regenerates in postUpgradeTasks, so this rule only
        # reports the lag until that PR merges.
        autofixable=False,
        since="0.12.0",
        orthogonal_gate="pkl-eval",
        rationale=(
            "The app-contract-toolkit ships fixes and new contract capabilities in "
            "every release; an app pinned to an old version regenerates stale "
            "artifacts, misses schema changes, and is the usual root cause of "
            "leftover scaffold placeholders (K009) and legacy-API drift (K002). The "
            "latest published version is read from the baked-in toolkit baseline "
            "(data/toolkit_baseline.json), regenerated from the toolkit's own "
            "PklProject and guarded against drift in CI, so the check stays correct "
            "offline inside any consumer repo."
        ),
        short_description=(
            "app-contract-toolkit dependency resolves to a version below the latest "
            "published one — bump and regenerate"
        ),
        full_description=(
            "The ``app-contract-toolkit`` dependency in ``contract/PklProject`` "
            "resolves (per ``contract/PklProject.deps.json``) to a version older "
            "than the latest the SDK publishes.\n"
            "\n"
            "The check uses the resolved lock as the ground truth for the version "
            "actually in use; a missing or stale lock is K003's concern, so K007 "
            "stays quiet in that case rather than guessing from a broad pin.\n"
            "\n"
            "**Fix:** merge the Renovate toolkit-bump PR: the self-hosted Renovate "
            "runner opens it and regenerates in postUpgradeTasks, so the remediation "
            "lane does not take this rule. By hand: bump the ``@<version>`` in "
            "``contract/PklProject`` to the "
            "latest, run ``pkl project resolve`` to refresh the lock, then "
            "regenerate with ``pkl eval -m . contract/app.pkl``. On a "
            "``renovate/**`` branch the self-hosted Renovate runner does this "
            "automatically via postUpgradeTasks.\n"
            "\n"
            "**Suppress** with ``// conformance: ignore[K007] <reason>`` on the "
            "``uri`` line (or the comment-only line directly above it) when a "
            "deliberate lag is justified.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.GUIDE,
            target="programs/areas/contract-toolkit.prose.md",
        ),
    ),
    RuleDefinition(
        id="K008",
        canonical_reference=(
            "atlan-openapi-app contract/PklProject — under the "
            '`["app-contract-toolkit"]` key the URI is '
            "`package://atlanhq.github.io/application-sdk/contracts/app-contract-toolkit@<version>`, "
            "the single SDK-published package. A fork, a local path, or a different "
            "host resolves a renderer nobody else in the fleet is using."
        ),
        fix_locus=FixLocus.CONTRACT,
        scope=RuleScope.APP,
        name="ToolkitSourceNonCanonical",
        tier=EnforcementTier.WARN,
        category="contract-toolkit",
        autofixable=True,
        since="0.12.0",
        orthogonal_gate="pkl-eval",
        rationale=(
            "Every app must consume the app-contract-toolkit from the single "
            "SDK-published package so the whole fleet generates from the same "
            "contract semantics and receives version bumps through the standard "
            "renovate flow. A dependency pointed at a fork, a local file path, or a "
            "different host silently diverges — it can pin behavior the SDK no "
            "longer supports and is invisible to the version floor (K007), which "
            "only compares against the canonical package. The canonical base URI is "
            "read from the baked-in toolkit baseline."
        ),
        short_description=(
            "app-contract-toolkit is sourced from a non-canonical base URI (fork / "
            "local path / wrong host)"
        ),
        full_description=(
            "The ``app-contract-toolkit`` dependency in ``contract/PklProject`` is "
            "pointed at a base URI other than the canonical SDK-published package "
            "(``package://atlanhq.github.io/application-sdk/contracts/"
            "app-contract-toolkit``).\n"
            "\n"
            'The dependency is identified by its ``["app-contract-toolkit"]`` '
            "mapping key (falling back to any URI whose path segment is "
            "``app-contract-toolkit``), so a fork under the canonical key is still "
            "caught.\n"
            "\n"
            "**Fix:** point the dependency at the canonical package "
            "``package://atlanhq.github.io/application-sdk/contracts/"
            "app-contract-toolkit@<latest>`` and run ``pkl project resolve``.\n"
            "\n"
            "**Suppress** with ``// conformance: ignore[K008] <reason>`` on the "
            "``uri`` line (or the comment-only line directly above it).\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/contract-toolkit.prose.md",
        ),
    ),
    RuleDefinition(
        id="K009",
        canonical_reference=(
            "atlan-metabase-app app/generated/manifest.json — the only single-brace token "
            "that survives generation is `{deployment_name}` in the task queues "
            "(e.g. atlan-metabase-{deployment_name}), which the platform substitutes at deploy "
            "time; the `{{credential}}`-style tokens in args are Automation Engine runtime "
            "substitutions and are legitimate too. Anything else ({app_name}, {name}) is a "
            "placeholder the toolkit was meant to fill and did not, usually because the "
            "pin predates the template."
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
        scope=RuleScope.APP,
        name="UnresolvedScaffoldPlaceholder",
        tier=EnforcementTier.BLOCK,
        category="contract-toolkit",
        autofixable=False,
        since="0.12.0",
        superseded_by="P074",
        orthogonal_gate="pkl-eval",
        rationale=(
            "A committed generated artifact that still contains a single-brace "
            "scaffold token such as {app_name} is shipping template text where a "
            "rendered value belongs — the current toolkit resolves {app_name} to the "
            "app's literal name, so a leftover means the artifact was generated by an "
            "outdated toolkit (or a legacy NativeApp.pkl base) and is objectively "
            "wrong on the wire, not merely stylistically stale. Because it is never a "
            "false positive (the {{...}} double-brace runtime tokens are excluded, "
            "and the one legitimate single-brace token {deployment_name} is not in "
            "the flagged set), this is a BLOCK-tier rule rather than the usual "
            "land-as-WARN default: the only correct resolution is to upgrade to the "
            "latest app-contract-toolkit and regenerate. "
            "Customer impact: the literal template token ships to the tenant on the "
            "wire — artifacts get rooted under a path segment named '{app_name}' or the "
            "marketplace record carries template text, so the customer's install or crawl "
            "fails on identity plumbing they can neither see nor fix."
        ),
        short_description=(
            "Superseded by P074: Generated artifact contains an unresolved single-brace scaffold "
            "placeholder ({app_name}, {name}, …) — upgrade the toolkit and regenerate"
        ),
        full_description=(
            "**Superseded by P074 AppNameNotDerived.** A placeholder left unrendered in a generated artifact is a name that is not the derived value. P074 reports it now, blocking; K009 no longer reports findings and the ID is kept so existing links resolve. Suppress P074, not K009.\n"
            "\n"
            "A committed generated artifact (``atlan.yaml``, ``app.yaml``, or a file "
            "under ``app/generated/``) contains a single-brace scaffold placeholder "
            "token — ``{app_name}``, ``{name}``, ``{app-name}``, "
            "``{entrypoint_name}``, ``{connection_name}``, and related scaffold "
            "vars.\n"
            "\n"
            "These are filled in by ``pkl eval``; a literal leftover means the "
            "artifact was generated by an outdated toolkit (or a legacy "
            "``NativeApp.pkl`` base) that never rendered the field. The current "
            "toolkit resolves ``{app_name}`` to the app's literal name, so this "
            "artifact is wrong as shipped — hence BLOCK, not WARN.\n"
            "\n"
            "Intentional ``{{credential}}`` / ``{{connection}}`` double-brace E2E "
            "runtime-substitution tokens are excluded, as is the legitimate "
            "``{deployment_name}`` deploy-time token the current toolkit still emits "
            "verbatim; none of these are ever flagged. In a YAML artifact, a token "
            "appearing only inside a ``#`` comment — e.g. an explanatory note "
            "documenting a runtime URL template such as "
            "``/workflows/v1/manifest?entrypoint={name}`` — is prose, not a "
            "leftover, and is likewise never flagged.\n"
            "\n"
            "**Fix (required):** upgrade ``app-contract-toolkit`` to the latest "
            "published version (see K007), migrate off any legacy ``NativeApp.pkl`` "
            "base (see K001), and regenerate with ``pkl eval -m . contract/app.pkl``. "
            "Never hand-edit the artifact to delete the token.\n"
            "\n"
            "**Suppress** with ``# conformance: ignore[P074] <reason>`` (P074 "
            "reports this now; ``ignore[K009]`` suppresses nothing) on the "
            "placeholder's line (or the comment-only line directly above it) — "
            "available for text artifacts; a placeholder in a ``.json`` output has "
            "no comment syntax to suppress and must be regenerated.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.GUIDE,
            target="programs/areas/contract-toolkit.prose.md",
        ),
    ),
    RuleDefinition(
        id="K010",
        canonical_reference=(
            "atlan-openapi-app app/generated/ — _e2e_base.py alongside _input.py, both "
            "emitted from contract/app.pkl. tests/e2e/test_connection_create.py imports "
            "that generated base, which is why the scaffold has to exist before the suite "
            "can be written."
        ),
        fix_locus=FixLocus.CONTRACT,
        scope=RuleScope.APP,
        name="E2EScaffoldingMissing",
        tier=EnforcementTier.WARN,
        category="contract-toolkit",
        autofixable=True,
        since="0.12.0",
        orthogonal_gate="pkl-eval",
        rationale=(
            "The toolkit emits app/generated/_e2e_base.py for every "
            "single-entrypoint app, and the SDK's E2E framework imports it; a "
            "missing file means the contract was never generated (or the output was "
            "deleted), so the app's E2E tests cannot resolve their typed base. "
            "Multi-entrypoint bundles emit E2E scaffolding into per-entrypoint "
            "subfolders instead, so the rule only applies when the contract "
            "declares no entrypoints block."
        ),
        short_description=(
            "Single-entrypoint contract/app.pkl exists but generated "
            "app/generated/_e2e_base.py is missing"
        ),
        full_description=(
            "A single-entrypoint ``contract/app.pkl`` exists but its generated E2E "
            "scaffolding ``app/generated/_e2e_base.py`` is absent. The toolkit emits "
            "this module unconditionally for single-entrypoint apps, and "
            "``application_sdk.testing.e2e`` imports it as the typed E2E base.\n"
            "\n"
            "Contracts that declare an ``entrypoints`` block (multi-entrypoint "
            "bundles) are out of scope — their E2E scaffolding lands in "
            "per-entrypoint subfolders, not the single-entrypoint path.\n"
            "\n"
            "**Fix:** regenerate with ``pkl eval -m . contract/app.pkl`` and commit "
            "the result.\n"
            "\n"
            "**Suppress** with ``// conformance: ignore[K010] <reason>`` on the "
            "``amends`` line of ``contract/app.pkl`` when the app legitimately ships "
            "no E2E scaffolding.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/contract-toolkit.prose.md",
        ),
    ),
    RuleDefinition(
        id="K011",
        canonical_reference=(
            "atlan-metabase-app atlan.yaml — a top-level `app_id`, generated from the "
            "`appId` assignment in atlan-metabase-app contract/app.pkl. It is the "
            "marketplace's identity for the app, so publishing without it 404s rather than "
            "creating something."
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
        scope=RuleScope.APP,
        name="AppIdMissingFromContract",
        tier=EnforcementTier.BLOCK,
        category="contract-toolkit",
        autofixable=True,
        since="0.14.0",
        orthogonal_gate="pkl-eval",
        rationale=(
            "app_id is the stable identity that maps the app to its Global "
            "Marketplace record. The release publish step "
            "(build-and-publish-app.yaml -> .github/scripts/parse_atlan_yaml.py) "
            "reads the top-level app_id out of the generated atlan.yaml and POSTs "
            "it to the GM; an empty value makes the GM return 404 creating the "
            "version, so the GitHub Release is cut and the image is pushed to "
            "GHCR but the version never appears in the marketplace. This is a "
            "silent, release-time-only failure: nothing in the app's own PR CI "
            "notices, and it stays broken across every subsequent release until "
            "someone reads the failed publish log. It regressed on a live "
            "connector when atlan.yaml became fully pkl-generated and the app_id, "
            "previously hand-carried in the file, was dropped because the pkl "
            "metadata block never declared it. BLOCK-tier because the only "
            "outcome of shipping without it is a broken release. "
            "Customer impact: the fix a customer is waiting on looks shipped from the "
            "inside (tag cut, image pushed) but never appears in the marketplace they "
            "install from — the customer stays on the broken version while everyone "
            "believes the release went out."
        ),
        short_description=(
            "atlan.yaml is present but declares no top-level app_id — the "
            "marketplace publish will 404"
        ),
        full_description=(
            "The committed ``atlan.yaml`` has no top-level ``app_id:`` key. "
            "``app_id`` is the app's Global Marketplace identity; the release "
            "publish step POSTs it to the GM, and an empty value returns a 404 so "
            "the release never reaches the marketplace even though the tag, the "
            "GitHub Release, and the GHCR image all succeed.\n"
            "\n"
            "``atlan.yaml`` is generated from ``contract/app.pkl`` and must not be "
            "hand-edited (K005 guards its provenance banner). Restore ``app_id`` "
            "at its source, in the pkl ``metadata`` block — its entries are "
            "emitted as top-level ``atlan.yaml`` keys, exactly as "
            "``release_model`` already is:\n"
            "\n"
            "    metadata {\n"
            '      ["release_model"] = "semver"\n'
            '      ["app_id"] = "<your-app-uuid>"\n'
            "    }\n"
            "\n"
            "Find ``<your-app-uuid>`` in the Global Marketplace admin UI (the app "
            "URL — ``/admin/#/apps/<app_id>/versions``) or in the ``app_id`` of a "
            "prior successful publish log. Then regenerate with ``pkl eval -m . "
            "contract/app.pkl`` (or ``uv run poe generate``) and commit the "
            "updated ``atlan.yaml``.\n"
            "\n"
            "**Suppress** with ``# conformance: ignore[K011] <reason>`` on the "
            "first line of ``atlan.yaml`` (or the line above) — but a suppression "
            "is almost never correct here: a semver app with no ``app_id`` cannot "
            "publish. It exists only for the rare non-published app that still "
            "ships an ``atlan.yaml``.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/contract-toolkit.prose.md",
        ),
    ),
    RuleDefinition(
        id="K012",
        canonical_reference=(
            "atlan-openapi-app pyproject.toml — `[tool.poe.tasks] generate.shell` is the "
            "standard task from application_sdk docs/guides/pkl-contracts.md, the "
            "same in every app (K036)."
        ),
        rule_interactions=(
            "K012 reports a missing or empty task only. A task that exists but runs "
            "something else is K036, so the two never report the same repo. Add the "
            "standard task as it is, or K036 fires next. If running it changes "
            "committed files, they were stale or hand-edited: diff atlan.yaml before "
            "committing, since regeneration drops hand-written comments."
        ),
        fix_locus=FixLocus.CONTRACT,
        scope=RuleScope.APP,
        name="GeneratePoeTaskMissing",
        tier=EnforcementTier.BLOCK,
        category="contract-toolkit",
        autofixable=True,
        since="0.14.0",
        orthogonal_gate="tests",
        rationale=(
            "``uv run poe generate`` is how a developer turns a contract change into "
            "the committed atlan.yaml, app.yaml and app/generated/**. CI does not run "
            "it: the freshness gate, Renovate's toolkit bump, certify and the image "
            "build regenerate through the SDK's own function and compare or replace "
            "the committed files. Without the task there is no local command that "
            "predicts their result, so people run whatever ``pkl eval`` they remember, "
            "copy part of its output, or edit a generated file by hand, and find out "
            "from a red check. BLOCK-tier because the fix is one copied block and "
            "every other generated-file rule tells the reader to run this task. "
            "Customer impact: a contract change whose files were not regenerated the "
            "way CI does it is held up at certify, so the release carrying a "
            "customer's fix waits while someone works out how to regenerate."
        ),
        short_description=(
            "pyproject.toml defines no [tool.poe.tasks.generate] task, so nothing "
            "regenerates the contract's output locally the way CI does"
        ),
        full_description=(
            "``pyproject.toml`` has a contract (a ``contract/`` directory exists) "
            "but ``[tool.poe.tasks]`` defines no ``generate`` task, or an empty one. "
            "Developers have no command that writes the files the SDK's checks "
            "regenerate and compare.\n"
            "\n"
            "Add the standard task.  Copy it from the SDK's "
            "``docs/guides/pkl-contracts.md`` (Step 3), which carries the current "
            "ruff version:\n"
            "\n"
            ".. code-block:: toml\n"
            "\n"
            "    [tool.poe.tasks]\n"
            '    generate.shell = """\n'
            "      set -e\n"
            '      PKL="$(python -m application_sdk.dev.pkl path)"\n'
            '      "$PKL" eval --project-dir contract -m . contract/app.pkl\n'
            "      uvx ruff==<version> check --fix --quiet --force-exclude "
            "app/generated\n"
            "      uvx ruff==<version> format --force-exclude app/generated\n"
            '    """\n'
            "\n"
            "``contract/app.pkl`` is the only root it evaluates.  A second "
            "credential contract a ``Makefile`` evaluates on its own belongs in "
            "``contract/app.pkl`` as an ``additionalCredentialConfigs`` entry.  "
            "Point a ``make generate`` target at ``uv run poe generate``.  Verify "
            "with ``uv run poe generate``: it must succeed and leave the generated "
            "tree unchanged.\n"
            "\n"
            "**Suppress** with ``# conformance: ignore[K012] <reason>`` on the "
            "``[tool.poe.tasks]`` header line (or the line above). Only justified "
            "for an app that is genuinely never published through the "
            "marketplace pipeline.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/contract-toolkit.prose.md",
        ),
    ),
    RuleDefinition(
        id="K013",
        canonical_reference=(
            "atlan-metabase-app app/generated/manifest.json — the `publish` node declares "
            "`app_name: publish` on atlan-publish-{deployment_name}, and the `qi` node "
            "declares `app_name: query-intelligence` on "
            "atlan-query-intelligence-{deployment_name}. Each system-app node names the app "
            "that owns its queue, never the connector doing the routing; K013 grades only "
            "such system-app and toolkit-owned nodes, not the connector's own extract node."
        ),
        fix_locus=FixLocus.CONTRACT,
        scope=RuleScope.APP,
        name="ManifestNodeAppNameMisattributed",
        tier=EnforcementTier.WARN,
        category="contract-toolkit",
        autofixable=False,
        since="0.18.0",
        superseded_by="P074",
        orthogonal_gate="pkl-eval",
        rationale=(
            "A DAG node's app_name is the identity its logs, metrics and "
            "failures are filed under: the SDK tags log records with it and the "
            "tenant's Workflow Center reads them back by it, so a wrong value "
            "makes the step's logs unreachable rather than merely mislabelled -- "
            "the step shows 'No error logs available for this pod' even though "
            "logging worked. Nothing else catches it, because the node still "
            "runs correctly: task_queue governs dispatch, so a misattributed "
            "node executes in the right place and only its telemetry goes to the "
            "wrong app. That is why the drift survived across the connector "
            "fleet unnoticed (CNCT-24, CNCT-129). Two signals establish the "
            "owning app independently. Automation Engine hosts none of the "
            "toolkit-owned workflows, so QueryIntelligenceWorkflow paired with "
            "app_name 'automation-engine' is impossible rather than merely "
            "suspect -- the signature of a contract that hand-wrote a raw "
            "DAGNode instead of the matching node class and inherited the "
            "default. Separately, a task queue naming a known system app says "
            "which worker polls the node whatever its workflow type. Both are "
            "exact-match checks against closed sets, so neither guesses."
        ),
        short_description=(
            "Superseded by P074: Generated manifest DAG node declares an app_name that disagrees "
            "with the app its workflow type or task queue says runs it"
        ),
        full_description=(
            "**Superseded by P074 AppNameNotDerived.** A node filed under a step name other than the app that runs it is now one of the manifest checks inside P074. P074 reports it now, blocking; K013 no longer reports findings and the ID is kept so existing links resolve. Suppress P074, not K013.\n"
            "\n"
            "A node in a committed generated ``manifest.json`` declares an "
            "``app_name`` that disagrees with the app actually running it. Two "
            "independent signals are checked, each against a closed set:\n"
            "\n"
            "**1. The workflow type.** Automation Engine hosts none of the "
            "toolkit-owned workflows -- each has its own worker:\n"
            "\n"
            "    QueryIntelligenceWorkflow -> query-intelligence\n"
            "    PublishWorkflow           -> publish\n"
            "    LineageWorkflow           -> lineage\n"
            "    PopularityWorkflow        -> popularity\n"
            "    NotificationWorkflow      -> notification-app\n"
            "\n"
            "One of these paired with ``app_name: automation-engine`` is drift by "
            "construction: the contract hand-wrote a raw ``DAGNode`` instead of "
            "the matching node class and inherited the default. An ``app_name`` "
            "set to some *other* value is left alone -- that may be a bespoke "
            "worker, which is the author's call.\n"
            "\n"
            "**2. The task queue.** A queue of the form ``atlan-<system-app>-...`` "
            "names the worker that polls the node, and so the app that runs it, "
            "whatever its workflow type. A disagreeing ``app_name`` is "
            "misattributed. Only the *app* segment is matched, against the known "
            "system apps -- the suffix (``-production``, "
            "``-{deployment_name}``, a tenant name) is not interpreted.\n"
            "\n"
            "Why nothing else catches it: ``task_queue`` governs dispatch, so a "
            "misattributed node still executes in the right place. Only its "
            "telemetry goes astray -- the logs are written under one identity and "
            "read back under another, so the step shows ``No error logs "
            "available for this pod`` even though logging worked.\n"
            "\n"
            "**Fix:** in ``contract/app.pkl``, either replace the hand-written "
            "``DAGNode`` with the matching built-in node class "
            "(``QueryIntelligenceNode``, ``PublishNode``, ``LineageNode``, "
            "``PopularityNode``, ``NotificationNode``), which sets ``appName`` "
            "and ``taskQueue`` together, or set ``appName`` explicitly to the app "
            "named in the finding. Then regenerate with ``pkl eval -m . "
            "contract/app.pkl``.\n"
            "\n"
            "**Change ``appName`` only.** The rule never asks for a ``taskQueue`` "
            "change: the queue is the routing decision, and in these manifests it "
            "is generally already right. Rewriting it would move where the node "
            "runs.\n"
            "\n"
            "**No suppression is available.** The finding is anchored on a "
            "generated ``.json`` artifact, which has no comment syntax to carry "
            "a directive -- as with K009, the only resolution is to fix the "
            "contract and regenerate. Never hand-edit ``manifest.json``.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.GUIDE,
            target="programs/areas/contract-toolkit.prose.md",
        ),
    ),
    RuleDefinition(
        id="K014",
        canonical_reference=(
            "atlan-metabase-app atlan.yaml — `release_model: semver`, declared rather than "
            "inherited. Leaving it out silently takes the 'cd' default, which "
            "auto-publishes on merge."
        ),
        fix_locus=FixLocus.CONTRACT,
        scope=RuleScope.APP,
        name="ReleaseModelUndeclared",
        tier=EnforcementTier.WARN,
        category="contract-toolkit",
        autofixable=True,
        since="0.18.0",
        orthogonal_gate="pkl-eval",
        rationale=(
            "release_model decides whether merging to main publishes the app to "
            "every tenant. The publish step reads it out of the committed "
            "atlan.yaml and defaults a missing key to 'cd' "
            "(.github/scripts/parse_atlan_yaml.py), so an app that never "
            "declares it auto-publishes to channel='all' on every merge -- not "
            "because anyone chose continuous delivery, but because the key was "
            "absent. That default is silent by construction: the app builds, "
            "tests and publishes successfully, so no gate has any reason to "
            "speak up, and the release model an app is actually running is "
            "invisible in review. A fleet sweep found 36 of 75 connectors in "
            "exactly that state, none of them deliberately. This rule does not "
            "prefer either model -- 'cd' is a legitimate choice -- it only "
            "requires that the choice be written down, so it is reviewable and "
            "cannot be inherited by accident."
        ),
        short_description=(
            "atlan.yaml declares no top-level release_model, so the app "
            "silently inherits the 'cd' default and auto-publishes on merge"
        ),
        full_description=(
            "The committed ``atlan.yaml`` has no usable top-level "
            "``release_model:`` key, or declares a value outside the allowed "
            "set.\n"
            "\n"
            "``release_model`` selects how the app reaches tenants:\n"
            "\n"
            "    cd      every merge to main publishes to channel='all'\n"
            "    semver  merges build only; a GitHub Release publishes to all\n"
            "\n"
            "A missing key is read as ``cd`` "
            "(``.github/scripts/parse_atlan_yaml.py``), so omitting it opts the "
            "app into fleet-wide publish-on-merge by default. Nothing else "
            "reports this: the omission breaks no build and fails no test, and "
            "the effective model never appears in a diff.\n"
            "\n"
            "**This rule takes no side between ``cd`` and ``semver``.** It fires "
            "only on an *undeclared* or *invalid* value. Declaring "
            "``release_model: cd`` explicitly satisfies it.\n"
            "\n"
            "``versioned`` is a deprecated alias for ``semver``, normalised on "
            "read; it is reported so it can be migrated.\n"
            "\n"
            "**Fix -- where the key goes depends on whether the contract emits "
            "atlan.yaml.** Determine that by running ``pkl eval -m <out> "
            "contract/app.pkl`` and checking whether ``atlan.yaml`` appears in "
            "the output. Do not infer it from the presence of "
            "``contract/app.pkl`` or from which template the contract "
            "``amends`` -- both are unreliable, and a ``NativeApp.pkl`` contract "
            "can still emit ``atlan.yaml`` through its own "
            "``additionalOutputFiles`` block.\n"
            "\n"
            "*The contract emits it* -- declare it at the source, in the pkl "
            "``metadata`` mapping, whose entries are emitted as top-level "
            "``atlan.yaml`` keys (the same untyped hatch K011 prescribes for "
            "``app_id``), then regenerate:\n"
            "\n"
            "    metadata {\n"
            '      ["release_model"] = "semver"\n'
            "    }\n"
            "\n"
            "If the contract instead builds ``atlan.yaml`` itself via an inline "
            '``additionalOutputFiles["atlan.yaml"]`` mapping, add the key to '
            "that mapping. Either way, never hand-edit a generated "
            "``atlan.yaml`` -- K005 guards its provenance banner and the next "
            "toolkit bump reverts the edit.\n"
            "\n"
            "*The contract does not emit it* -- ``atlan.yaml`` is hand-owned; "
            "add ``release_model:`` to it directly.\n"
            "\n"
            "**Suppress** with ``# conformance: ignore[K014] <reason>`` on the "
            "first line of ``atlan.yaml`` (or the line above the key). A "
            "suppression is rarely the right answer: declaring the value is one "
            "line and is the entire point of the rule.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/contract-toolkit.prose.md",
        ),
    ),
    RuleDefinition(
        id="K015",
        canonical_reference=(
            "atlan-metabase-app app/generated/manifest.json — no legacy_workflow_types "
            "block, and app/connector.py declares none either. Agreement between the two "
            "is the invariant; absence on both sides is the ordinary compliant state, and "
            "an app that needs the block has to declare it in both places."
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
        scope=RuleScope.APP,
        name="LegacyWorkflowTypeContractDrift",
        tier=EnforcementTier.BLOCK,
        category="contract-toolkit",
        autofixable=False,
        since="0.23.0",
        orthogonal_gate="tests",
        rationale=(
            "An inbound-only workflow type alias keeps a worker answering a "
            "pre-migration Temporal type that external callers have not stopped "
            "dispatching. Once an app carries a contract tree the alias is "
            "declared twice: in the generated manifest's legacy_workflow_types "
            "block, which is the contracted declaration site, and in the SDK's "
            "App.legacy_workflow_types class attribute, which is what actually "
            "registers with the worker. Neither site validates the other, and a "
            "disagreement is silent in both directions. An alias only in the "
            "manifest is one the contract advertises and the worker rejects: the "
            "unmigrated caller keeps dispatching and keeps failing, which is the "
            "exact outage the alias existed to prevent. An alias only in code is "
            "one P016 no longer credits, so a genuinely routed entry point reads "
            "as drift and the app is blocked on a false finding. Nothing else "
            "notices either shape -- the app builds, the contract generates, and "
            "the mismatch only surfaces as a dispatch failure in production.\n"
            "\n"
            "Customer impact: an alias exists because unmigrated callers are "
            "still dispatching a pre-migration workflow type. When the manifest "
            "advertises an alias the worker never registered, every one of those "
            "callers keeps failing at dispatch -- the crawl simply never starts, "
            "and the contract says it should. That is the precise outage the "
            "alias was added to prevent, reintroduced silently.\n"
            "\n"
            "This blocks rather than warns because P016 -- itself a blocking "
            "rule -- now routes off the manifest block. A drifted block does not "
            "merely go unnoticed; it changes what another blocking rule "
            "concludes, so the two must be held together at the same strength. "
            "Apps whose declaration already drifts from the manifest block go "
            "red at this tier and are fixed after the release that turns the "
            "check on for them."
        ),
        short_description=(
            "the manifest's legacy_workflow_types block and the SDK App's "
            "legacy_workflow_types declaration do not agree"
        ),
        full_description=(
            "The generated ``app/generated/**/manifest.json`` "
            "``legacy_workflow_types`` block and the SDK ``App`` subclass's "
            "``legacy_workflow_types`` class attribute must declare the same "
            "``alias -> entry-point`` pairs and the same expiry.\n"
            "\n"
            "The rule fires on four shapes:\n"
            "\n"
            "* an alias declared in code that the manifest does not carry;\n"
            "* an alias declared in the manifest that the ``App`` does not;\n"
            "* a ``removal_version`` that differs between the two sites;\n"
            "* per-entry-point manifests that disagree with each other (the "
            "block is app-level, so every copy must be identical).\n"
            "\n"
            "A ``legacy_workflow_types`` assignment the scan cannot read "
            "statically -- a variable, a comprehension -- is reported too: the "
            "comparison cannot be made at all, so neither agreement nor drift "
            "can be established.\n"
            "\n"
            "Only the class attribute registers the alias with the worker. Only "
            "the manifest block is read by P016 when it decides whether a bare "
            "DAG node routes an entry point. That split is why drift is "
            "invisible: each site is individually well-formed.\n"
            "\n"
            "**Fix -- declare the same thing twice, on purpose.** In the "
            "contract:\n"
            "\n"
            ".. code-block:: pkl\n"
            "\n"
            "    legacyWorkflowTypes {\n"
            "      new LegacyWorkflowTypeSpec {\n"
            '        alias = "LegacyCrawlerWorkflow"\n'
            '        entrypoint = "crawler"\n'
            "      }\n"
            "    }\n"
            '    legacyWorkflowTypesRemovalVersion = "4.2.0"\n'
            "\n"
            "then regenerate, and in the app:\n"
            "\n"
            ".. code-block:: python\n"
            "\n"
            "    class MyApp(App):\n"
            "        legacy_workflow_types = {\n"
            '            "LegacyCrawlerWorkflow": "crawler",\n'
            "        }\n"
            '        legacy_workflow_types_removal_version = "4.2.0"\n'
            "\n"
            "The block is app-level, so for a multi-entrypoint bundle the **same** "
            "block goes on every entry point's contract and every generated "
            "manifest carries an identical copy. The bundle root renders no "
            "manifest and refuses the declaration at eval time.\n"
            "\n"
            "An app with no ``app/generated/`` tree is out of scope: the class "
            "attribute is then the only declaration site and there is nothing to "
            "compare.\n"
            "\n"
            "**Suppress** with ``# conformance: ignore[K015] <reason>`` above the "
            "``App`` subclass. Suppressing leaves the two sites free to diverge, "
            "and P016 keeps routing off the manifest either way.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.GUIDE,
            target="programs/areas/contract-toolkit.prose.md",
        ),
    ),
    RuleDefinition(
        id="K016",
        canonical_reference=(
            "atlan-metabase-app app/generated/artifact_schemas.json — one entry per "
            "FileReference field the entrypoint contracts declare. An undescribed "
            "FileReference is an artefact the platform cannot validate or render."
        ),
        fix_locus=FixLocus.CONTRACT,
        scope=RuleScope.APP,
        name="EntrypointArtifactSchemaMissing",
        tier=EnforcementTier.WARN,
        category="contract-toolkit",
        autofixable=False,
        since="0.23.0",
        orthogonal_gate="pkl-eval",
        rationale=(
            "Data crosses app boundaries as files, and at every hand-off the "
            "producer's idea of the artifact's shape and the consumer's idea of "
            "it are independent beliefs that nothing checks. A production RCA "
            "traced 73 days of frozen lineage to one column that had become a "
            "string where the consumer expected a timestamp; every workflow in "
            "the chain reported success throughout, because each one did "
            "exactly what its own code said and no layer compared the two "
            "beliefs. Checksums do not help -- storage integrity attests that "
            "the bytes read are the bytes written and is explicit that this "
            "proves nothing about the artifact being semantically what the "
            "reader expects. artifactSchemas is where the shape gets written "
            "down, and this rule requires it exactly where the hand-off is "
            "public: an entry point's contracts are read by another app or by "
            "the DAG, so an undeclared FileReference there is an interface "
            "nobody can check. Internal @task contracts are deliberately "
            "exempt -- that processing is the app's own, and the app decides "
            "whether it wants the check. The absence of a declaration is a "
            "structural fact about two committed files, not a heuristic, so "
            "this rule cannot produce a false positive; it needs only a "
            "deprecation window, which the SDK's matching registration-time "
            "warning provides."
        ),
        short_description=(
            "An entry point's input/output contract declares a FileReference "
            "field that no artifactSchemas entry describes"
        ),
        full_description=(
            "An entry point's ``input``/``return`` contract declares a "
            "``FileReference`` field -- directly or inherited from a base or "
            "SDK mixin -- and the entry point's committed "
            "``artifact_schemas.json`` carries no entry keyed by that field "
            "name.\n"
            "\n"
            "**Why the entry-point boundary specifically.** An entry point's "
            "contracts are public by definition: another app or the platform "
            "DAG reads them. The default ``run()`` method is registered as an "
            "*implicit* entry point carrying the same metadata as an explicit "
            "``@entrypoint``, so the rule is uniformly every entry point's "
            "``input_type`` and ``output_type`` and needs no special-casing. "
            "Internal ``@task`` contracts never become entry points and are "
            "exempt.\n"
            "\n"
            "**Both directions are checked.** For a cross-app hand-off the "
            "*consumer* declares what it requires of its input, and the "
            "producer references the consumer's published declaration rather "
            "than re-authoring the field list -- so an entry point's Input "
            "carries declarations exactly like its Output does.\n"
            "\n"
            "**Fix -- declare the shape in the contract, then regenerate.** "
            "``artifactSchemas`` is a per-entry-point pkl property, keyed by "
            "the contract field name (never by a storage path):\n"
            "\n"
            "    artifactSchemas {\n"
            '      ["raw_queries"] = new ArtifactSchema {\n'
            '        format = "parquet"   // or "ndjson"\n'
            "        fields {\n"
            "          new ArtifactField {\n"
            '            name = "QUERY_ID"\n'
            '            type = "string"\n'
            '            description = "Warehouse-assigned query id; the join key."\n'
            "          }\n"
            "        }\n"
            "      }\n"
            "    }\n"
            "\n"
            "Then ``pkl eval -m . contract/app.pkl``. A single-entry-point app "
            "emits ``app/generated/artifact_schemas.json``; a multi-entry-point "
            "bundle emits ``app/generated/{entrypoint}/artifact_schemas.json`` "
            "per entry point. Declaring ``artifactSchemas`` on a bundle *root* "
            "is a generation error -- the root has no contract model, so a key "
            "there could not name a real field.\n"
            "\n"
            "Never hand-edit the generated ``artifact_schemas.json``: it is a "
            "pkl eval output and the next toolkit run reverts the edit.\n"
            "\n"
            "**Model-declared fields are exempt, and need no suppression.** A "
            "``FileReference`` field carrying the SDK's ``AssetArtifact`` marker "
            "is already declared -- by ``pyatlan_v9``'s ``Asset`` rather than by "
            "a field map -- and the SDK's interceptor validates it against the "
            "whole model. The asset hand-off is 500+ types and 4000+ properties, "
            "so any envelope authored for one is a partial restatement of "
            "``Asset``, and picking ``required`` from what one connector happens "
            "to emit encodes a connector-local observation as a cross-app "
            "contract. The commonest case needs nothing from the app at all: "
            "``ExtractionOutput.transformed_files`` is the SDK's own field, so "
            "every subclass of it inherits the exemption (FND-1863).\n"
            "\n"
            "**Suppress** with ``# conformance: ignore[K016] <reason>`` on the "
            "field declaration, or on the contract class definition for a field "
            "inherited from a base. Suppressing states that this hand-off is "
            "deliberately unchecked -- which is a defensible call for an "
            "artifact no other app reads, and the wrong call for one that "
            "crosses an app boundary.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.GUIDE,
            target="programs/areas/contract-toolkit.prose.md",
        ),
    ),
    RuleDefinition(
        id="K017",
        canonical_reference=(
            "atlan-openapi-app app/generated/artifact_schemas.json — `output_file` is "
            "declared ndjson, and app/connector.py's transform writes exactly that: one "
            "`entity_bytes()` line per entity into openapi_metadata.json, returned as "
            "`FileReference(local_path=str(output_file))`. The Python and the schema are two "
            "statements about one file, "
            "and only one of them is checked at runtime."
        ),
        fix_locus=FixLocus.CONTRACT,
        scope=RuleScope.APP,
        name="ArtifactSchemaWriterMismatch",
        tier=EnforcementTier.WARN,
        category="contract-toolkit",
        autofixable=False,
        since="0.23.0",
        orthogonal_gate="pkl-eval",
        rationale=(
            "K016 requires a declaration where a hand-off is public. This rule "
            "is the next failure along: the declaration exists, and the app's "
            "own Python contradicts it. That is worse than no declaration at "
            "all -- an absent one is visibly absent, while a stale one reads as "
            "a true statement about the file, so a consuming app trusts it and "
            "builds on it. The same production RCA that motivated ADR-0020 "
            "traced 73 days of frozen lineage to a column whose real type had "
            "drifted from what the reader expected; every workflow in the chain "
            "reported success throughout, because each did exactly what its own "
            "code said and no layer compared the two beliefs. A writer moving "
            "on without its declaration is exactly how that gap opens. The SDK "
            "finds the same disagreement at runtime, but only once a run has "
            "produced the artifact and only in the environment that ran it; "
            "this rule finds it in review, before merge, where it costs "
            "nothing.\n"
            "\n"
            "It warns rather than blocks because it is inference about code "
            "rather than a structural fact about two committed files: the check "
            "resolves the writer's path and record type through local "
            "assignments, and although every unresolvable shape is dropped "
            "rather than guessed at, a WARN tier is the honest disposition for "
            "a rule whose evidence is a read of Python rather than a diff of "
            "two artifacts. Nothing in the fleet declares artifact schemas yet, "
            "so adopting it blocks no app either way."
        ),
        short_description=(
            "A declared artifact schema disagrees with the Python that writes "
            "the artifact"
        ),
        full_description=(
            "An ``artifactSchemas`` entry in the committed "
            "``artifact_schemas.json`` contradicts the app's own writer for the "
            "same ``FileReference`` contract field.\n"
            "\n"
            "Two disagreements are reported:\n"
            "\n"
            "* **Format.** The writer builds the field's ``FileReference`` from "
            "a path whose extension the declared ``format`` cannot be -- a "
            "``.parquet`` path declared ``ndjson``, or a ``.jsonl``/``.ndjson``/"
            "``.json`` path declared ``parquet``. Any other extension, and a "
            "reference to a directory, is skipped: a partitioned-parquet "
            "directory has no extension to disagree with.\n"
            "* **Fields.** The record class the writer serialises into the "
            "artifact declares a field -- directly or inherited -- that the "
            "declaration does not describe. Declared nested paths "
            "(``attributes.columns[].name``) are compared at their top-level "
            "segment, since that is the level a record class exposes.\n"
            "\n"
            "**What the rule will not do.** Resolution is module-scoped and "
            "deliberately narrow. A path variable is followed only within the "
            "file it is assigned in; a name assigned two different extensions, "
            "a handle opened from two different paths, and a write whose "
            "argument names more than one candidate record class are each "
            "recorded as unknown rather than resolved by choosing. Only classes "
            "defined in the scanned repo count as record types, so a writer "
            "that serialises through a mapper or a library model is invisible "
            "to the field half of the rule. A record class that renames fields "
            "on the wire (``rename=``, ``Field(alias=...)``, "
            "``alias_generator=``) is skipped entirely, because its attribute "
            "names are not the artifact's field names. Every one of those is a "
            "deliberate false negative.\n"
            "\n"
            "**Fix -- change whichever side is wrong.** If the declaration is "
            "right, correct the writer. If the writer is right, edit the pkl "
            "contract and regenerate:\n"
            "\n"
            "    artifactSchemas {\n"
            '      ["transformed_entities"] = new ArtifactSchema {\n'
            '        format = "ndjson"\n'
            "        fields {\n"
            "          new ArtifactField {\n"
            '            name = "typeName"\n'
            '            type = "string"\n'
            '            description = "Atlan type this record instantiates."\n'
            "          }\n"
            "        }\n"
            "      }\n"
            "    }\n"
            "\n"
            "Then ``pkl eval -m . contract/app.pkl``. Never hand-edit the "
            "generated ``artifact_schemas.json``: it is a pkl eval output and "
            "the next toolkit run reverts the edit.\n"
            "\n"
            "**Suppress** with ``# conformance: ignore[K017] <reason>`` on the "
            "``FileReference`` construction. Suppressing states that the "
            "declaration and the writer are allowed to disagree, which leaves "
            "the consuming side reading an assertion the producer does not "
            "honour.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.GUIDE,
            target="programs/areas/contract-toolkit.prose.md",
        ),
    ),
    RuleDefinition(
        id="K018",
        canonical_reference=(
            "atlan-metabase-app app/generated/manifest.json — every key under "
            "$.dag.extract.inputs.args (credential, connection, extraction_method, "
            "agent_json, include_collections, exclude_collections) is a field the "
            "entrypoint's Input contract declares. An arg the contract cannot receive is "
            "dropped on the way in, silently."
        ),
        fix_locus=FixLocus.CONTRACT,
        scope=RuleScope.APP,
        name="ManifestArgNotDeclaredOnInputContract",
        tier=EnforcementTier.WARN,
        category="contract-toolkit",
        autofixable=True,
        since="0.24.0",
        orthogonal_gate="tests",
        rationale=(
            "K006 checks that a manifest's $.extract.outputs.<field> references "
            "resolve against the entrypoint's Output contract. Nothing checked the "
            "other direction, and that is the direction that loses customer "
            "configuration. contract-toolkit 0.9.0 moved manifest args out of the "
            "args.metadata{} envelope into flat top-level slots; an app whose Input "
            "contract still declares only the nested shape silently stops receiving "
            "every filter and toggle, because Pydantic drops undeclared keys before "
            "model_dump(). The trap that makes it invisible is that "
            "allow_unbounded_fields=True looks like protection but is not — it "
            "suppresses the SDK's unknown-key error without setting "
            "extra='allow', so the keys are still dropped. Nothing in either "
            "language's own tooling notices: pkl compiles the manifest with no "
            "visibility into the Python model, and the model validates happily "
            "against a payload missing nothing it knows about. Measured directly "
            "on a connector app: feeding it the flat args its own manifest "
            "declares logs 'Unknown keys in payload ... silently dropped by "
            "Pydantic: [extraction_method, fetch_partitions, include_filter, "
            "temp_table_regex]' and yields metadata == {}. The failure is "
            "fail-open — an empty include-filter means crawl everything — so it "
            "reaches the customer as a catalogue flood rather than an error.\n"
            "\n"
            "The same flattening has a second, platform-side failure path that "
            "this rule cannot see and must not be confused with: the workflow "
            "re-render in atlan-local-marketplace-app recovers config by matching "
            "template paths, so a relocated key is dropped from the published DAG "
            "before the payload ever reaches the app (CONNECT-1318, and its own "
            "build_allparams_flat docstring documents the limitation). An app that "
            "passes K018 is still exposed to that one; it needs an identity-keyed "
            "read-merge on the platform write paths, tracked separately in "
            "APPPLAT-371. K018's scope is strictly what the app itself controls — "
            "whether the payload it *is* sent can be received."
        ),
        short_description=(
            "app/generated/**/manifest.json sends an extract-node arg the "
            "entrypoint's Input contract cannot receive"
        ),
        full_description=(
            "A **flat** key in the ``extract`` node's ``inputs.args`` of a "
            "committed ``app/generated/**/manifest.json`` — ``args.<key>``, not "
            "``args.metadata.<key>`` — is not declared on the "
            "corresponding entrypoint's Python ``Input`` contract, directly or via "
            "any inherited base class or SDK mixin — and the contract does not set "
            "Pydantic ``extra='allow'``.\n"
            "\n"
            "The Automation Engine sends the key at runtime; Pydantic drops it "
            "before ``model_dump()`` and the entrypoint runs on the field's "
            "default. For an include/exclude filter that default is empty, and an "
            "empty include-filter means crawl everything — the failure is "
            "fail-open, so it surfaces as unexpected assets in the catalogue "
            "rather than as a workflow error.\n"
            "\n"
            "Keys still inside an ``args.metadata`` envelope are **not** checked "
            "here: an app still emitting that envelope consumes it by design "
            "until it migrates, so demanding flat declarations of those keys "
            "would be wrong. The envelope itself is K020.\n"
            "\n"
            "Args wired to a **non-value widget** are not checked either: the "
            "``Sage`` / ``SageV2`` preflight runner (typically "
            '``preflight_check = "{{preflight-check}}"``) and the presentational '
            "``InfoBanner``. Preflight checks execute in the UI through "
            "``Handler.preflight_check``; no SDK runtime path reads the arg, so "
            "dropping it is harmless and declaring a field to receive it changes "
            "nothing. The widget is read from the generated config JSON beside the "
            "manifest (``config.properties.<form-key>.ui.widget``, every branch of "
            "a ``conditional``); it is the same non-value classification K019 "
            "applies (FND-3519).\n"
            "\n"
            "**Which contract.** The entrypoint's ``Input`` is the first "
            "parameter annotation of its ``@entrypoint`` method, or of an "
            "undecorated ``async def run`` on a class that subclasses, directly "
            "or through in-repo bases in any file, ``App`` or an SDK App template "
            "(``SqlApp``, ``BaseMetadataExtractor``, ``SqlMetadataExtractor``, "
            "``IncrementalSqlMetadataExtractor``, ``SqlQueryExtractor``) imported "
            "from ``application_sdk``. A same-named local class, or one imported "
            "from any other module, is not an App base. When the app writes no "
            "``run()`` of its own and inherits it unchanged from a template that "
            "defines one, the contract is that template's ``run()`` input — "
            "``ExtractionInput`` for ``SqlApp`` and ``SqlMetadataExtractor``, "
            "``IncrementalExtractionInput`` for "
            "``IncrementalSqlMetadataExtractor``, ``QueryExtractionInput`` for "
            "``SqlQueryExtractor`` — because the runtime validates the payload "
            "against exactly that model. A contract the app declares beside it "
            "(such as a generated ``AppInputContract``) is not bound to any "
            "entrypoint, so an arg only it declares is still dropped and is "
            "reported. Only when no entrypoint is visible at all "
            "(``BaseMetadataExtractor`` defines no ``run()``) does the rule "
            "fall back to the app's sole live ``ExtractionInput`` descendant.\n"
            "\n"
            "**Scope.** This rule checks only that the app can *receive* the "
            "payload the Automation Engine sends it. A filter can also be lost "
            "upstream, in the platform's workflow re-render, before the payload "
            "is built at all (CONNECT-1318 / APPPLAT-371) — same fail-open "
            "symptom, different failing step, not detectable from an app repo. "
            "Passing K018 does not clear an app of that one.\n"
            "\n"
            "**Fix** — any one of:\n"
            "\n"
            "* declare the field on the entrypoint's ``Input`` model;\n"
            "* mix in the SDK base that already supplies it — "
            "``application_sdk.templates.contracts.sql_metadata.ExtractionInput`` "
            "provides ``include_filter``, ``exclude_filter``, ``temp_table_regex`` "
            "and ``extraction_method``;\n"
            "* or set ``model_config = ConfigDict(extra='allow')`` when the app "
            "genuinely wants to read arbitrary AE-supplied keys off "
            "``model_extra``.\n"
            "\n"
            "**Do not** add a ``@model_validator(mode='before')`` that folds the flat "
            "keys back into a ``metadata`` dict. It makes the value reachable again, "
            "so it looks like a fix, but it rebuilds the nested envelope the platform "
            "moved away from: the app goes on reading "
            "``workflow_args['metadata']['some-kebab-key']`` instead of a typed "
            "field, the contract still does not describe what the app consumes, and "
            "the next key relocation breaks it in exactly the same way. Flat args "
            "are the contract — receive them as declared fields. The rule does not "
            "inspect validators at all, so a legitimate normaliser neither exempts "
            "an app nor implicates one.\n"
            "\n"
            "``allow_unbounded_fields=True`` does **not** satisfy this rule, and the "
            "difference from ``extra='allow'`` is the entire point. That SDK class "
            "kwarg suppresses the unknown-key *error* only; it does not set Pydantic "
            "``extra='allow'``, so the keys are still dropped before "
            "``model_dump()``. Real ``extra='allow'`` keeps them in ``model_extra`` "
            "and does satisfy the rule.\n"
            "\n"
            "**Never hand-edit** ``app/generated/manifest.json`` to work around a "
            "finding — it is a ``pkl eval`` output (K004/K005 and the generated-"
            "artifact freshness gate catch a hand-edited manifest). If the arg is "
            "genuinely not wanted, remove it from ``contract/app.pkl`` and re-run "
            "``pkl eval -m . contract/app.pkl``.\n"
            "\n"
            "**Suppress** with ``# conformance: ignore[K018] <reason>`` on the "
            "``Input`` class definition (or the comment-only line directly above "
            "it) — or, for an app that inherits a template's ``run()``, on the "
            "app class definition, where that finding is anchored.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/contract-toolkit.prose.md",
        ),
    ),
    RuleDefinition(
        id="K019",
        canonical_reference=(
            "atlan-metabase-app contract/app.pkl — each uiConfig form key has a matching "
            "`{{...}}` placeholder in app/generated/manifest.json (include-collections, "
            "exclude-collections). A form key with no placeholder collects a value from "
            "the customer that never reaches the workflow."
        ),
        fix_locus=FixLocus.CONTRACT,
        scope=RuleScope.APP,
        name="FormKeyMissingFromManifestArgs",
        tier=EnforcementTier.WARN,
        category="contract-toolkit",
        autofixable=True,
        since="0.24.0",
        orthogonal_gate="pkl-eval",
        rationale=(
            "The manifest args template is not only how a value reaches the run — "
            "it is also the persistence schema. The connection's DefaultParameters "
            "are populated from that template, so a form key absent from it is not "
            "stored, and the frontend rehydrate strips it on the next Update. One "
            "omission therefore produces two symptoms: the setting never takes "
            "effect, and the user watches their input vanish when they reopen the "
            "form. The second symptom reads as a frontend bug, which is how this "
            "class gets filed against the wrong team and stays open. In WARE-1323 "
            "five of six regex form keys were exposed in the Snowflake crawler form "
            "but missing from the args template; the gap survived roughly six "
            "months because every layer worked in isolation and no test pinned the "
            "chain together. Both sides are statically comparable — the widgets in "
            "contract/app.pkl's uiConfig and the {{...}} placeholders in the "
            "generated manifest — so this is exactly the drift CI should catch "
            "instead of a customer."
        ),
        short_description=(
            "a contract/app.pkl uiConfig form key has no matching {{...}} "
            "placeholder in any generated manifest.json"
        ),
        full_description=(
            "A form key declared as a widget in ``contract/app.pkl``'s ``uiConfig`` "
            "block has no matching ``{{form-key}}`` placeholder anywhere in the "
            "committed ``app/generated/**/manifest.json`` files.\n"
            "\n"
            "The Automation Engine substitutes ``{{...}}`` only for keys present in "
            "the args template, so the value never reaches ``workflow_args`` and "
            "the field falls back to its default. Worse, the connection's "
            "``DefaultParameters`` are populated *from* that same template: a field "
            "absent from it is never persisted, and the frontend rehydrate strips "
            "it when the connection is reopened for Update. The user sets the "
            "value, saves, comes back, and it is gone (WARE-1323).\n"
            "\n"
            "**Fix:** wire the key into the ``extract`` node's args in "
            "``contract/app.pkl`` and regenerate with "
            "``pkl eval -m . contract/app.pkl``. If the field is genuinely unused, "
            "remove the widget instead — leaving a dead control in the wizard is "
            "how the next person re-reports the same bug. Add a regression test "
            "asserting every form key in the contract has a matching ``{{...}}`` in "
            "the args template.\n"
            "\n"
            "The rule reports in one direction only. A ``{{...}}`` placeholder with "
            "no matching form key (``{{credential}}``, ``{{agent-json}}``) is an "
            "SDK-injected system arg, not a user-facing field, and is never "
            "flagged.\n"
            "\n"
            "**Never hand-edit** ``app/generated/manifest.json`` to add the "
            "placeholder — it is a ``pkl eval`` output and the next toolkit run "
            "reverts the edit.\n"
            "\n"
            "**Suppress** with ``// conformance: ignore[K019] <reason>`` on the "
            "widget's line in ``contract/app.pkl`` (or the comment-only line "
            "directly above it) — for example a field the frontend consumes "
            "directly and deliberately never sends to the workflow.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/contract-toolkit.prose.md",
        ),
    ),
    RuleDefinition(
        id="K020",
        canonical_reference=(
            "atlan-metabase-app app/generated/manifest.json — the extract node's args are "
            "flat top-level keys, not wrapped in the legacy `args.metadata{}` envelope. "
            "Toolkit 0.9.0 flattened them, and an app still emitting the envelope loses "
            "every key the SDK's input model does not name."
        ),
        fix_locus=FixLocus.CONTRACT,
        scope=RuleScope.APP,
        name="ManifestArgsLegacyNestedEnvelope",
        tier=EnforcementTier.WARN,
        category="contract-toolkit",
        autofixable=False,
        since="0.24.0",
        orthogonal_gate="pkl-eval",
        rationale=(
            "Flat top-level args are the contract, and every layer of the stack "
            "already agrees on that: contract-toolkit's flatManifestArgs defaults "
            "to true ('Set to false only for legacy apps that intentionally "
            "consume args.metadata'), ExtractionInput declares the standard config "
            "set flat, and the SDK's _normalize_ae_payload canonicalises a nested "
            "payload up into those flat fields. An app still emitting "
            "args.metadata{} is the only layer holding the old shape, and it pays "
            "for it twice: its Input contract cannot be checked by K018 (the keys "
            "are not where the contract says they are), and it is carrying an "
            "unexploded migration. Measured 2026-09-01 across 34 apps: 6 "
            "entrypoints across 5 apps still nest. Three set flatManifestArgs = "
            "false explicitly; two do not set it at all and would render flat "
            "today, so their committed manifest simply predates the flattening — "
            "proved by a third app on the same toolkit with the same unset flag "
            "that renders flat. That second group is the dangerous one: the next "
            "regeneration flips nested to flat, and that transition is exactly "
            "where the platform re-render drops config, because it recovers "
            "values by matching template paths and a relocated key resolves to "
            "nothing. The migration has to happen; the rule exists so it happens "
            "deliberately, with the published workflows checked, instead of as a "
            "side effect of someone's unrelated regenerate."
        ),
        short_description=(
            "the extract node still emits the legacy args.metadata{} envelope "
            "instead of flat top-level args"
        ),
        full_description=(
            "The ``extract`` node of a committed ``app/generated/**/manifest.json`` "
            "carries an ``args.metadata{}`` block instead of flat top-level args.\n"
            "\n"
            "``flatManifestArgs`` defaults to ``true`` in the toolkit, so a modern "
            "contract renders flat with no configuration at all. There are two "
            "ways to end up nested, and the fix differs:\n"
            "\n"
            "* **Explicit opt-out** — ``contract/app.pkl`` sets "
            "``flatManifestArgs = false``. Remove the override rather than setting "
            "it ``true`` (the default already is), move whatever the app reads out "
            "of ``args.metadata`` onto declared flat fields on its ``Input`` "
            "contract, and regenerate with ``pkl eval -m . contract/app.pkl``. A "
            "contract that also sets ``manifestMetadataArgs`` is pinning specific "
            "keys into the envelope and has to unpick that in the same change.\n"
            "* **Stale artifact** — the contract does not set the flag, so it would "
            "render flat today; the committed manifest predates the flattening and "
            "was never regenerated. Regenerate and commit the result.\n"
            "\n"
            "**Regenerating is the risky moment, so do it deliberately.** Published "
            "workflow versions carry the nested shape. The platform's workflow "
            "re-render recovers config by matching template *paths*, so a key "
            "moving from ``args.metadata.x`` to ``args.x`` resolves to nothing and "
            "is stripped from the published DAG — the failure is fail-open, so an "
            "emptied include-filter means the next crawl takes everything "
            "(CONNECT-1318 / APPPLAT-371). After the first re-render, verify "
            "published workflows still carry their filters instead of assuming. "
            "Coordinate with the platform-side read-merge work if the app has "
            "live tenants with non-trivial filters.\n"
            "\n"
            "Once flat, declare the migrated keys on the entrypoint's ``Input`` "
            "contract so K018 covers them from then on.\n"
            "\n"
            "**Never hand-edit** ``app/generated/manifest.json`` to flatten it by "
            "hand — it is a ``pkl eval`` output and the next toolkit run reverts "
            "the edit.\n"
            "\n"
            "**Suppress** with ``// conformance: ignore[K020] <reason>`` in "
            "``contract/app.pkl`` when an app is deliberately staying on the legacy "
            "envelope for now — a suppression here is a statement that the "
            "migration is scheduled, not that the shape is fine.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.GUIDE,
            target="programs/areas/contract-toolkit.prose.md",
            note="Check published workflows before flipping nested->flat args",
        ),
    ),
    RuleDefinition(
        id="K021",
        canonical_reference=(
            "atlan-mysql-app app/generated/_input.py — `AppInputContract` subclasses "
            "`ExtractionInput` and redeclares no filter field, so it inherits "
            '`include_filter: FilterMap | str` and the SDK\'s mode="before" coercer. '
            "Re-typing the field locally is what drops the json_schema_extra that "
            "coercer keys on, which is why the inherited shape is the compliant one."
        ),
        fix_locus=FixLocus.CONTRACT,
        scope=RuleScope.APP,
        name="FilterFieldRejectsAeString",
        tier=EnforcementTier.WARN,
        category="contract-toolkit",
        autofixable=True,
        since="0.26.0",
        orthogonal_gate="tests",
        rationale=(
            "K018 checks that an include_*/exclude_* arg is declared on the "
            "entrypoint's Input contract; it deliberately does not look at the "
            "field's type. That leaves the type half of the same hand-off "
            "unchecked, and the type is what breaks next. Since "
            "contract-toolkit 0.9.0 the Automation Engine renders filters as flat "
            "top-level JSON strings — '{}' or '{\"^db$\": [\"^schema$\"]}' — not "
            "structured objects. A contract that types the field as a strict dict "
            "with no string-acceptance path rejects that string, and the run dies "
            "at Pydantic validation. Where K018's failure is fail-open (a dropped "
            "key silently defaults, and an empty include-filter crawls "
            "everything), K021's is fail-closed: the whole workflow crashes before "
            "it starts. Nothing else catches it statically — pkl compiles the "
            "manifest with no visibility into the Python model, and the model "
            "itself is well-formed; the mismatch only surfaces at runtime, on the "
            "tenant, as a crash the customer sees. It is the class atlan-looker-app "
            "and atlan-fabric-app hit (CONNECT-1333 / CONNECT-1389). The rule keys "
            "on two exact, structural acceptance conditions — a str union "
            "(including a bare ExtractionInput subclass that inherits "
            "FilterMap | str), or an app-local mode='before' validator — and "
            "stays silent whenever the contract chain cannot be fully resolved, "
            "so it prefers a false negative to a false positive. Redeclaring a "
            "strict dict under ExtractionInput is not safe: the live SDK coercer "
            "opts out when the type override drops json_schema_extra."
        ),
        short_description=(
            "An entrypoint Input contract types an include_*/exclude_* filter as a "
            "strict dict that rejects the flat JSON string the Automation Engine "
            "sends"
        ),
        full_description=(
            "An ``include_*`` / ``exclude_*`` filter field on the entrypoint's "
            "Python ``Input`` contract is typed as a (possibly ``Annotated``) "
            'strict ``dict`` — with no ``str`` union and no ``mode="before"`` '
            "validator — so it cannot accept the value the Automation Engine "
            "actually sends.\n"
            "\n"
            "Since contract-toolkit 0.9.0 the AE renders include/exclude filters "
            "as flat top-level JSON **strings** (``'{}'``, "
            '``\'{"^db$": ["^schema$"]}\'``), not structured objects. Pydantic '
            "validates the incoming string against a strict ``dict`` field, the "
            "coercion fails, and the workflow crashes at validation before it does "
            "any work — the fail-closed sibling of K018's fail-open dropped-key "
            "case. This is the CONNECT-1333 / CONNECT-1389 class.\n"
            "\n"
            "**Fix** — make the field accept the string, any one of:\n"
            "\n"
            "* **union with ``str``** — ``include_filter: FilterMap | str`` (or "
            "``dict[str, list[str]] | str``). Pydantic then tries the ``str`` arm "
            "and the JSON string validates;\n"
            "* **mix in ``ExtractionInput`` without redeclaring a strict dict** — "
            "``application_sdk.templates.contracts.sql_metadata.ExtractionInput`` "
            "already types the fields as ``FilterMap | str``. A type override "
            "(``include_filter: dict[str, Any]``) drops the SDK "
            "``json_schema_extra`` the live ``_coerce_filter`` keys on, so the "
            "inherited validator does **not** coerce the AE string; or\n"
            "* **add your own before-validator** — a "
            '``@field_validator("<field>", mode="before")`` (or a '
            '``mode="before"`` ``@model_validator``) on the contract that coerces '
            "the string yourself. An ``after``-mode validator does **not** count: "
            "it runs after field validation, so the string is already rejected.\n"
            "\n"
            "This is the type half of the same hand-off K018 guards by field name; "
            "an app can pass K018 (the field is declared) and still fail K021 (the "
            "declared type is wrong). Both are WARN and app-scoped, and both no-op "
            "on any repo without ``app/generated/``.\n"
            "\n"
            "**Suppress** with ``# conformance: ignore[K021] <reason>`` on the "
            "``Input`` class definition (or the comment-only line directly above "
            "it) — for example when the string is genuinely coerced by a path the "
            "static check cannot follow.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/contract-toolkit.prose.md",
        ),
    ),
    RuleDefinition(
        id="K027",
        canonical_reference=(
            "atlan-metabase-app app/contracts.py — `MetabaseInput` and "
            "`MetabaseOutput` are distinct from `LineageInputTaskInput` and "
            "`LineageInputTaskOutput`. Unique contract class names avoid ledger key "
            "collisions."
        ),
        scope=RuleScope.APP,
        name="EntrypointContractClassNameCollision",
        tier=EnforcementTier.WARN,
        category="contract-toolkit",
        autofixable=True,
        since="0.43.0",
        orthogonal_gate="tests",
        rationale=(
            "The contract ledger keys every entrypoint contract by its bare class "
            "name, and the class registry B005/B006 and the ledger generator build is "
            "first-wins by that name. Two entrypoints that bind different classes "
            "under one name therefore share one ledger identity: one contract's "
            "fields are checked against the other's, or one contract drops out of "
            "the ledger and its field removals go unchecked. The runtime never "
            "notices, because the SDK validates with the class object, so nothing "
            "fails until a breaking contract change ships unguarded. Before "
            "contract-toolkit named bundle classes per entrypoint, every "
            "app/generated/<entrypoint>/_input.py declared class AppInputContract, "
            "so an app binding the generated classes directly collided by "
            "construction. Most multi-entrypoint apps already give each entrypoint "
            "a unique class; the rule keeps the rest from regressing. "
            "Customer impact: a breaking change to one entrypoint's contract (a "
            "removed or retyped field) passes the B005 gate whenever the other class "
            "under the same name still declares that field, so the release ships and "
            "a tenant's saved workflow config for that entrypoint loses the value or "
            "fails validation. The fix is a mechanical rename."
        ),
        short_description=(
            "two entrypoints bind different Input/Output contract classes that "
            "share one bare class name"
        ),
        full_description=(
            "Two or more entrypoints bind Input or Output contract classes that "
            "are declared in different places but reach the contract ledger under "
            "the same bare class name.\n"
            "\n"
            "Each annotation is resolved through imports (including "
            "``import x as y`` and ``from pkg import module``), module-level "
            "rebindings such as ``AppInputContract = CrawlerAppInputContract``, and "
            "string annotations to the in-repo class that declares it. A binding "
            "reaches the ledger under two names: the import-de-aliased name the "
            "annotation uses, and the declaring class's own name. A collision is "
            "one such name reached from two distinct declarations. One class "
            "reused by two entrypoints is not a collision, and SDK classes "
            "(``application_sdk.*``) are never checked: they are the same class "
            "everywhere and the ledger does not record them.\n"
            "\n"
            "**Fix:** give each entrypoint's contract a unique class name: "
            "regenerate with a contract-toolkit that names bundle input classes "
            "``<Entrypoint>AppInputContract`` and import or subclass that unique "
            "name, not the ``AppInputContract`` alias the generated module keeps "
            "for backward compatibility. A subclass of the alias still resolves "
            "its base by the shared bare name, so its ledger entry can carry "
            "another entrypoint's fields. Then regenerate the contract ledger; "
            "fields the old shared name recorded but the contract never had "
            "now report as B005 and are marked ``sunset`` in the ledger.\n"
            "\n"
            "**Suppress** with ``# conformance: ignore[K027] <reason>`` on the "
            "entrypoint method definition (or the comment-only line directly above "
            "it).\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/contract-toolkit.prose.md",
        ),
    ),
    RuleDefinition(
        id="K029",
        canonical_reference=(
            "atlan-mysql-app contract/app.pkl — its deploy block sets "
            "`dapr { objectstore = true }`, which renders `deploy.dapr.objectstore: "
            "true` in atlan.yaml so the chart mounts the object-store component the "
            "SDK requires."
        ),
        rule_interactions=(
            "When the finding anchors on atlan.yaml, the file is generated: a "
            "hand-edit is erased by the next regeneration and trips the freshness "
            "gate (K005). Fix contract/app.pkl (or bump the toolkit, whose default "
            "is now true) and run the repo's own generate task."
        ),
        fix_locus=FixLocus.CONTRACT,
        scope=RuleScope.APP,
        name="DeploymentObjectStoreDisabled",
        tier=EnforcementTier.WARN,
        category="contract-toolkit",
        autofixable=True,
        since="0.56.0",
        orthogonal_gate="pkl-eval",
        rationale=(
            "The SDK requires the deployment object store: every app reads and "
            "writes artifacts, credential files and observability exports through "
            "it, and worker and handler startup builds it unconditionally. The "
            "atlan-app chart omits the objectstore Dapr component when atlan.yaml "
            "carries deploy.dapr.objectstore: false, so such an app's pods fail "
            "at startup. The setting usually arrives by accident: contract-toolkit "
            "defaulted objectstore to false, and the toolkit renders the whole "
            "dapr block as soon as any other component is enabled, so declaring "
            "only dapr { secretstore = true } emitted objectstore: false. The "
            "rule moves that failure from the deploy to the PR. WARN while the "
            "fleet's existing findings are counted and fixed; it is a candidate "
            "for BLOCK once they are, since no app built on the SDK starts "
            "without the store. "
            "Customer impact: the app's worker and handler cannot start on the "
            "tenant, so every workflow of that app fails until the contract is "
            "fixed and the app redeployed."
        ),
        short_description=(
            "deploy.dapr.objectstore is false — the chart drops the object store "
            "the SDK requires, and the app cannot start"
        ),
        full_description=(
            "The app's contract sets ``objectstore = false`` in its "
            "``deploy.dapr`` block, or its generated ``atlan.yaml`` carries "
            "``deploy.dapr.objectstore: false``. The SDK requires the deployment "
            "object store and fails at startup with "
            "``DeploymentObjectStoreMissingError`` when the chart omits it.\n"
            "\n"
            "The finding anchors on the explicit assignment in ``contract/*.pkl`` "
            "when there is one, and otherwise on ``atlan.yaml`` — the case where "
            "an older contract-toolkit defaulted ``objectstore`` to ``false`` "
            "because another Dapr component was enabled.\n"
            "\n"
            "**Fix:** set ``objectstore = true`` in the contract's ``dapr`` block "
            "(or remove the explicit ``false`` and take a contract-toolkit whose "
            "default is ``true``), then regenerate with the repo's generate task "
            "and commit the updated ``atlan.yaml``:\n"
            "\n"
            "    deploy = new DeployConfig {\n"
            "      dapr { objectstore = true; secretstore = true }\n"
            "    }\n"
            "\n"
            "**Suppress** with ``// conformance: ignore[K029] <reason>`` on the "
            "``objectstore = false`` line of the contract (or the comment-only "
            "line above it), or ``# conformance: ignore[K029] <reason>`` on the "
            "``objectstore:`` line of ``atlan.yaml``. A suppression is almost "
            "never correct: no app built on the SDK starts without the store.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/contract-toolkit.prose.md",
        ),
    ),
    RuleDefinition(
        id="K030",
        canonical_reference=(
            "atlan-mysql-app contract/app.pkl — its deploy block's `dapr` sets "
            "`objectstore = true` and `secretstore = true`, which renders "
            "`deploy.dapr.secretstore: true` in atlan.yaml so the deployer mounts "
            "the secret store the SDK resolves credentials through."
        ),
        rule_interactions=(
            "Sibling of K029 (the object store). When the finding anchors on "
            "atlan.yaml, the file is generated: a hand-edit is erased by the next "
            "regeneration and trips the freshness gate (K005). Fix contract/app.pkl "
            "(or bump the toolkit, whose default follows the app's credentials) and "
            "run the repo's own generate task."
        ),
        fix_locus=FixLocus.CONTRACT,
        scope=RuleScope.APP,
        name="CredentialSecretStoreDisabled",
        tier=EnforcementTier.WARN,
        category="contract-toolkit",
        autofixable=True,
        since="0.57.0",
        orthogonal_gate="pkl-eval",
        rationale=(
            "The SDK resolves every credential through the Dapr secret store: "
            "preflight, resolve_credential_raw and context.get_secret all read it. "
            "The Local Marketplace deployer fills each Dapr component atlan.yaml "
            "leaves out with its own default, which turns the secret store on, but "
            "honours an explicit deploy.dapr.secretstore: false. Once contract-toolkit "
            "defaulted objectstore to true, every contract with a deploy block "
            "rendered a full dapr block, including secretstore: false, so a "
            "credential app lost its secret store on its next regeneration. The rule "
            "moves that failure from the tenant to the PR. WARN while the fleet's "
            "existing findings are counted and fixed; a candidate for BLOCK once "
            "they are. "
            "Customer impact: every credential lookup returns HTTP 500, so preflight "
            "and every workflow run of the app fail until the contract is fixed and "
            "the app redeployed."
        ),
        short_description=(
            "deploy.dapr.secretstore is false on an app that resolves credentials — "
            "every credential lookup fails"
        ),
        full_description=(
            "The app resolves credentials — a contract under ``contract/`` that "
            "amends ``App.pkl`` keeps ``hasCredentialConfig`` on (the default "
            'unless ``type = "system"``) or declares '
            "``additionalCredentialConfigs`` — but its contract sets "
            "``secretstore = false`` in ``deploy.dapr``, or its generated "
            "``atlan.yaml`` carries ``deploy.dapr.secretstore: false``. The "
            "deployer then leaves out the Dapr secret store, and every credential "
            "lookup fails with HTTP 500.\n"
            "\n"
            "The finding anchors on the explicit assignment in ``contract/*.pkl`` "
            "when there is one, and otherwise on ``atlan.yaml`` — the case where a "
            "contract-toolkit release rendered ``secretstore: false`` because the "
            "contract did not set it.\n"
            "\n"
            "**Fix:** remove the explicit ``false`` (contract-toolkit renders "
            "``true`` for an app with credentials) or set it to ``true``, then "
            "regenerate with the repo's generate task and commit the updated "
            "``atlan.yaml``:\n"
            "\n"
            "    deploy = new DeployConfig {\n"
            "      dapr { objectstore = true; secretstore = true }\n"
            "    }\n"
            "\n"
            "**Suppress** with ``// conformance: ignore[K030] <reason>`` on the "
            "``secretstore = false`` line of the contract (or the comment-only line "
            "above it), or ``# conformance: ignore[K030] <reason>`` on the "
            "``secretstore:`` line of ``atlan.yaml``. A suppression is almost never "
            "correct: an app with credentials cannot resolve them without the store.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/contract-toolkit.prose.md",
        ),
    ),
    RuleDefinition(
        id="K031",
        canonical_reference=(
            "atlan-mysql-app contract/app.pkl — its `deploy` block's `pools` env "
            "sets only `ATLAN_TENANT_ID` and never `ATLAN_TASK_QUEUE`, so the "
            "worker derives its queue from the application and deployment names "
            "and the on-demand variant polls its own."
        ),
        rule_interactions=(
            "For a contract app atlan.yaml is generated: a hand-edit is erased by "
            "the next regeneration and trips the freshness gate (K005). Fix "
            "contract/app.pkl (or bump the toolkit) and run the repo's own "
            "generate task. O005 shares the same helper, "
            "application_sdk.common.task_queue, for task queues an app builds by "
            "hand."
        ),
        scope=RuleScope.APP,
        name="PinnedWorkerTaskQueue",
        tier=EnforcementTier.WARN,
        category="contract-toolkit",
        autofixable=False,
        since="0.62.0",
        rationale=(
            "The SDK derives the worker's Temporal task queue as "
            "atlan-{ATLAN_APPLICATION_NAME}-{ATLAN_DEPLOYMENT_NAME}, and the chart "
            "suffixes the deployment name with -od for the on-demand variant, so "
            "each variant polls its own queue. An explicit ATLAN_TASK_QUEUE in "
            "atlan.yaml (or the contract that generates it) overrides the "
            "derivation, so the -od worker polls the base queue too. When a worker "
            "pod is lost the temporal-activity-rerouter moves the retry to "
            "atlan-<app>-<deployment>-od; KEDA starts the od worker, nothing polls "
            "that queue, and the run hangs. WARN while the fleet's existing "
            "findings are fixed; one known app still pins it, to a legacy queue "
            "name that differs from its app name, so its fix is a queue "
            "migration, not a deletion. "
            "Customer impact: a run whose worker pod is lost hangs until the "
            "workflow timeout (hours) instead of retrying in minutes."
        ),
        short_description=(
            "ATLAN_TASK_QUEUE is pinned in the deploy env — the on-demand worker "
            "polls the wrong queue and retries hang"
        ),
        full_description=(
            "A deploy or pool ``env`` block of the contract (``contract/**/*.pkl``) or the ``deploy.env`` "
            "or ``pools.<name>.env`` of ``atlan.yaml`` sets ``ATLAN_TASK_QUEUE``. "
            "That overrides the SDK's per-deployment queue "
            "``atlan-{app}-{deployment}``, so the on-demand (``-od``) worker polls "
            "the base queue and the retries the activity rerouter moves to the "
            "``-od`` queue are never picked up. The run hangs until its timeout.\n"
            "\n"
            'The finding anchors on the ``["ATLAN_TASK_QUEUE"] =`` line in the '
            "contract when there is one (the same key in ``overrides`` is not an env var), and otherwise on the key in "
            "``atlan.yaml``. An app with no ``contract/`` is still checked.\n"
            "\n"
            "**Fix:** if the pinned value is the queue the SDK derives anyway "
            "(``atlan-<app name>-<deployment>``), delete the line, then regenerate "
            "with the repo's generate task and commit the updated ``atlan.yaml`` "
            "(an app with no contract deletes the line from ``atlan.yaml`` "
            "directly):\n"
            "\n"
            "    env {\n"
            "      // no ATLAN_TASK_QUEUE: the SDK derives the queue\n"
            "    }\n"
            "\n"
            "If it pins a different, legacy queue name, deleting it moves the "
            "worker off the queue the manifest dispatches to (``taskQueuePrefix`` "
            "or a node ``taskQueue``) and the scaling trigger follows. First move "
            "both to the derived name, or suppress with a reason.\n"
            "\n"
            "**Suppress** with ``// conformance: ignore[K031] <reason>`` on the "
            "``ATLAN_TASK_QUEUE`` line of the contract (or the comment-only line "
            "above it), or ``# conformance: ignore[K031] <reason>`` on the "
            "``ATLAN_TASK_QUEUE:`` line of ``atlan.yaml``. A suppression is almost "
            "never correct: the pinned queue breaks on-demand retries.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.GUIDE,
            target="programs/areas/contract-toolkit.prose.md",
        ),
    ),
    RuleDefinition(
        id="K032",
        canonical_reference=(
            "application_sdk contract-toolkit/examples/pools/app.pkl — `cold` is "
            "a key after the first, so the toolkit renders it as a dedicated "
            "worker pool with its own task queue, the one a task routed with "
            'pool="cold" is sent to; `hot`, the first key, is the main worker '
            "and polls the base queue."
        ),
        rule_interactions=(
            "K033 is the other half of the same cross-check: a dedicated pool "
            "no task routes to. Renaming a pool in the contract without "
            "renaming its pool= trips both. The contract is the source of "
            "atlan.yaml, so regenerate after changing deploy.pools (K005)."
        ),
        scope=RuleScope.APP,
        name="TaskPoolNotDeployed",
        tier=EnforcementTier.BLOCK,
        category="contract-toolkit",
        autofixable=False,
        since="0.62.0",
        rationale=(
            '@task(pool="x") routes the task\'s activities to '
            "atlan-<app>-<deployment>-x (resolve_pool_queue). Only a worker pool "
            "the chart deploys polls that queue, and the contract-toolkit "
            "deploys one for each deploy.pools key after the first; the first "
            "key is the main worker, which polls the base queue. The @task "
            "validator checks only that the name is kebab-case, so a typo, a "
            "pool removed from the contract, or the main worker's own key sends "
            "every call of the task to a queue nothing polls. ADR-0016 rejected "
            "per-call routing because it reopens exactly this failure and "
            "promised a build-time gate for decoration-time routing; this is "
            "that gate. BLOCK: no app in the fleet names an undeployed pool "
            "today, and the failure is a hang, not a degradation. "
            "Customer impact: every run that reaches the task hangs until its "
            "activity or workflow timeout (hours) and then fails."
        ),
        short_description=(
            "@task(pool=) names a pool the app does not deploy — its activities "
            "go to a queue no worker polls and hang"
        ),
        full_description=(
            'A ``@task(pool="x")`` (``application_sdk.app.task``) names a '
            "pool that is not a dedicated worker pool of the app. A dedicated "
            "pool is a ``deploy.pools`` key **after the first** in "
            "``contract/**/*.pkl`` (or, with no contract pools, in the "
            "``pools:`` mirror of ``atlan.yaml``), a ``deploy.workerPools[]`` "
            "``name`` in ``atlan.yaml``, or a pool with a non-empty "
            "``ATLAN_POOL_<POOL>_QUEUE`` in the main worker's env (the first "
            "pool's ``env`` in the contract, or ``deploy.env`` in "
            "``atlan.yaml``): the workflow runs on the main worker, so a pool's "
            "own ``env`` or ``overrides`` never reaches it. The first ``pools`` key is the app's "
            "main worker: it polls ``atlan-<app>-<deployment>``, not "
            "``atlan-<app>-<deployment>-<key>``, so naming it in ``pool=`` "
            "is also a finding.\n"
            "\n"
            "``pool=`` is read from a string literal or a module-level string "
            "constant of the same module; any other expression is not checked.\n"
            "\n"
            "**Fix:** correct the name to a declared pool, or declare the pool "
            "after the first key and regenerate ``atlan.yaml`` with the repo's "
            "generate task:\n"
            "\n"
            "    deploy = new DeployConfig {\n"
            "      pools {\n"
            '        ["default"] = new Pool { }   // main worker\n'
            '        ["heavy"] = new Pool { }     // @task(pool="heavy")\n'
            "      }\n"
            "    }\n"
            "\n"
            "To run the task on the main worker, drop ``pool=``.\n"
            "\n"
            "**Suppress** with ``# conformance: ignore[K032] <reason>`` on the "
            "``pool=`` line. A suppression is almost never correct: the task's "
            "activities are never picked up.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.GUIDE,
            target="programs/areas/contract-toolkit.prose.md",
        ),
    ),
    RuleDefinition(
        id="K033",
        canonical_reference=(
            "application_sdk application_sdk/app/registry.py — "
            "`resolve_pool_queue` derives the queue a task routed to a pool is "
            "sent to; a dedicated pool that no task names never receives work."
        ),
        rule_interactions=(
            "K032 is the other half of the same cross-check: a pool= naming a "
            "pool the app does not deploy. A renamed pool trips both; fix the "
            "pair together. Regenerate atlan.yaml after changing deploy.pools "
            "(K005)."
        ),
        scope=RuleScope.APP,
        name="UnusedWorkerPool",
        tier=EnforcementTier.WARN,
        category="contract-toolkit",
        autofixable=False,
        since="0.62.0",
        rationale=(
            "Every deploy.pools key after the first renders its own worker "
            "deployment, KEDA scaler and on-demand mirror, and each one costs "
            "Temporal worker-deployment versions. A pool no @task(pool=) names "
            "never receives an activity, which usually means the task that was "
            "meant to use it lost or misspelled its pool= (the K032 side of the "
            "same mistake) or the pool outlived the task. WARN, not BLOCK: an "
            "app can route to a pool by means this check cannot see. "
            "Customer impact: none directly; an idle pool is cost and a sign "
            "the intended routing is not happening."
        ),
        short_description=(
            "A dedicated worker pool is declared but no @task(pool=) routes to it"
        ),
        full_description=(
            "A ``deploy.pools`` key after the first in ``contract/**/*.pkl`` "
            "(or, with no contract pools, in the ``pools:`` mirror of "
            "``atlan.yaml``) is not named by any ``@task(pool=...)`` in the "
            "app's Python. The first key is the main worker and is never "
            "flagged. The rule stays silent when any ``pool=`` value is not a "
            "string literal or module-level string constant, since that task "
            "may be the pool's user.\n"
            "\n"
            '**Fix:** route the task meant for it with ``@task(pool="<key>")``, '
            "or delete the pool and regenerate ``atlan.yaml``.\n"
            "\n"
            "**Suppress** with ``// conformance: ignore[K033] <reason>`` on the "
            "pool's key line in the contract (or the comment-only line above "
            "it), or ``# conformance: ignore[K033] <reason>`` on the key line of "
            "``atlan.yaml`` — for a pool the app routes to by other means.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.GUIDE,
            target="programs/areas/contract-toolkit.prose.md",
        ),
    ),
    RuleDefinition(
        id="K034",
        canonical_reference=(
            "atlan-mysql-app contract/app.pkl — its first pool sets no keda block, "
            "so the main worker takes the platform's scaling defaults; its "
            'overrides ["vpa"] entry sets enabled = true and updateMode = '
            '"Auto", so VPA sizes the worker\'s requests.'
        ),
        rule_interactions=(
            "When the finding anchors on a generated atlan.yaml, a hand-edit is "
            "erased by the next regeneration and trips the freshness gate (K005): "
            "fix the contract's first pool or overrides and run the repo's own "
            "generate task."
        ),
        scope=RuleScope.APP,
        name="WorkerScalingOverride",
        tier=EnforcementTier.BLOCK,
        category="contract-toolkit",
        autofixable=False,
        since="0.63.0",
        rationale=(
            "The platform decides how the main worker scales and how VPA sizes "
            "it: the atlan-app chart, the tenant's profile and the marketplace's "
            "injected defaults, all of which change over time. An app-level "
            "override of those settings freezes one app's choice on every tenant, "
            "and it is rarely deliberate: a fleet sweep found KEDA turned off with "
            "no recorded reason on apps that kept 200+ idle pods running, and a "
            "one-hour cooldown with VPA off on an app that parsed for about 14 "
            "hours a week on about 1,400 pod-hours. So the rule flags the "
            "override itself, without comparing it to a default value: "
            "keda.enabled: false, a keda.minReplicaCount that keeps workers "
            "running while the queue is empty, any keda.cooldownPeriod, and "
            'vpa.enabled: false or vpa.updateMode "Off". A running activity '
            "already keeps its worker, so no cooldown is needed to protect a long "
            "task. BLOCK, because the warning went unread: atlan-auth-app carried "
            "keda.enabled: false, K034 flagged it on two PRs (Dec 2 and Dec 7, "
            "2026), the gate still passed, and the finding sat in the job log and "
            "the SARIF output, so 1.0.0 shipped with one always-on worker per "
            "tenant (FND-5991). A deliberate override (an always-on host, a "
            "first-run memory spike VPA has no history for) stays possible with "
            "a suppression, which records the reason so the choice is visible. "
            "Promoted with a backlog, not after one fell below a threshold "
            "(schema-contract.md 6.3): at promotion, 26 of the 116 fleet apps "
            "with an atlan.yaml carried an unsuppressed K034 finding on their "
            "default branch, so the block is aimed at what a change adds. A "
            "pull-request or merge-queue run compares with its base and excuses "
            "inherited findings, and a soft-mode run reports the backlog without "
            "failing. An enforced-mode repo's push to its default branch is a "
            "whole-repo run, so an app there with an override fixes or suppresses "
            "it before it takes this release. "
            "Customer impact: every tenant that installs the app runs an always-on "
            "worker whose cost lands on the platform, about $160-250/day for "
            "atlan-auth-app 1.0.0 (FND-5991); idle workers and fixed requests "
            "are the cost."
        ),
        short_description=(
            "The main worker overrides the platform's scaling or VPA defaults"
        ),
        full_description=(
            "The app's rendered ``atlan.yaml`` sets one of these under the "
            "``deploy:`` block's ``keda`` or ``vpa``. Each is not recommended, so "
            "each is flagged:\n"
            "\n"
            "* ``keda.enabled: false`` — the main worker never scales to zero;\n"
            "* a ``keda.minReplicaCount`` that keeps workers running while the "
            "queue is empty;\n"
            "* any ``keda.cooldownPeriod`` — the platform's idle time no longer "
            "applies;\n"
            '* ``vpa.enabled: false`` or ``vpa.updateMode: "Off"`` — the '
            'requests stay fixed. Only a quoted ``"Off"`` counts: an unquoted '
            "``Off`` loads as ``false``, which the chart does not read as off.\n"
            "\n"
            "The rule states no default values; those live in the platform. Only "
            "the main worker is checked; server scaling (``serverKeda``, "
            "``serverScaling``, ``kedaHttpAddOn``) and the other worker pools are "
            "not. For an app whose contract renders ``atlan.yaml``, the finding "
            "anchors on the contract line that sets the value: the first pool's "
            '``keda`` or ``vpa`` block, or a ``["keda"]`` / ``["vpa"]`` entry '
            "of ``overrides``. A pool ``vpa = new VpaConfig { … }`` without "
            "``enabled = true`` renders ``enabled: false``, so the finding anchors "
            "on that block. Otherwise, including a contract with "
            "``emitAtlanYaml = false``, it anchors on ``atlan.yaml``.\n"
            "\n"
            "**Fix:** set ``keda.enabled`` / ``vpa.enabled`` to ``true``, remove "
            "``keda.minReplicaCount`` and ``keda.cooldownPeriod``, and do not set "
            '``updateMode`` to ``"Off"``. Removing only an ``enabled`` key is '
            "not enough: while the ``keda`` or ``vpa`` block stays, the chart's own "
            "default (off) applies. Then regenerate ``atlan.yaml`` with the repo's "
            "generate task, or edit it when it is hand-maintained.\n"
            "\n"
            "**Suppress** a deliberate override with "
            "``// conformance: ignore[K034] <reason>`` on its contract line (or "
            "the comment-only line above it), or "
            "``# conformance: ignore[K034] <reason>`` on its line of "
            "``atlan.yaml``. In ``atlan.yaml`` a suppression can name one setting: "
            "``ignore[K034:keda-disabled]``, ``ignore[K034:min-replicas]``, "
            "``ignore[K034:cooldown]`` or ``ignore[K034:vpa-disabled]``.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.GUIDE,
            target="programs/areas/contract-toolkit.prose.md",
        ),
    ),
    RuleDefinition(
        id="K035",
        canonical_reference=(
            "atlan-metabase-app contract/PklProject.deps.json — once the 1.0.0 "
            "fleet rollout lands, the lock resolves the `app-contract-toolkit` pin "
            "in contract/PklProject to 1.0.0 or later, and its contract/app.pkl "
            'amends "@app-contract-toolkit/App.pkl", the only base the 1.0.0 '
            "toolkit still ships."
        ),
        rule_interactions=(
            "K001/K002 list the legacy modules a 0.x contract still uses; on "
            "toolkit 1.0.0 those modules are gone and `pkl eval` fails on them, "
            "so clear K001/K002 (move the contract to App.pkl) before the bump. "
            "While K035 fires, K007 (version lag) is not reported for the same "
            "pin: the floor already names the bump. A missing or unparseable lock "
            "is K003's finding, not K035's."
        ),
        fix_locus=FixLocus.CONTRACT,
        scope=RuleScope.APP,
        name="ToolkitBelowFloor",
        tier=EnforcementTier.BLOCK,
        category="contract-toolkit",
        # Not autofixable: a 0.x contract can carry K001/K002 constructs that the
        # 1.0.0 toolkit no longer evaluates, so the bump is a migration that
        # needs a human. Renovate opens the pin bump itself.
        autofixable=False,
        since="0.67.0",
        orthogonal_gate="pkl-eval",
        rationale=(
            "contract-toolkit 1.0.0 removed NativeApp.pkl, NativeAppBundle.pkl, "
            "Config.pkl, Credential.pkl, Renderers.pkl and emitEntrypoints "
            "(FND-5564). A repo that stays on, or drops back to, a 0.x toolkit "
            "can keep a contract built on those modules, which K001/K002 only "
            "report and which no 1.0.0 consumer can evaluate. The floor makes "
            "1.0.0 the minimum, so the legacy surface cannot come back through "
            "the pin (FND-5567). The floor is a fixed version, independent of "
            "the latest toolkit K007 compares against, so a later toolkit "
            "release does not move it. "
            "BLOCK from the start, unlike K007: it is meant to merge only after "
            "the 1.0.0 fleet rollout (FND-5568) has moved every active app to "
            "1.0.0, which is the condition the ticket set for raising it to "
            "BLOCK. A pull-request or merge-queue run compares with its base and "
            "excuses inherited findings, so an app with tracked baseline work "
            "still on 0.x keeps green PRs, and a soft-mode run reports without "
            "failing; the block is aimed at a change that lowers the pin. An "
            "enforced-mode repo's push to its default branch is a whole-repo "
            "run, so an app there still on 0.x bumps or suppresses before it "
            "takes this release. "
            "Customer impact: a contract on a 0.x toolkit cannot take any "
            "toolkit fix released after 1.0.0, so a contract or manifest bug "
            "fixed in the toolkit stays in front of the customer until the app "
            "migrates."
        ),
        short_description=(
            "app-contract-toolkit resolves to a version below the 1.0.0 floor — "
            "move the contract to App.pkl and bump"
        ),
        full_description=(
            "The ``app-contract-toolkit`` dependency in ``contract/PklProject`` "
            "resolves (per ``contract/PklProject.deps.json``) to a version below "
            "1.0.0.\n"
            "\n"
            "Toolkit 1.0.0 removed ``NativeApp.pkl``, ``NativeAppBundle.pkl``, "
            "``Config.pkl``, ``Credential.pkl``, ``Renderers.pkl`` and "
            "``emitEntrypoints``; ``App.pkl`` is the only contract base.  The "
            "floor is fixed at 1.0.0 and does not follow the latest published "
            "version (that lag is K007, WARN).\n"
            "\n"
            "The resolved lock is the ground truth for the version in use, as "
            "for K007.  When the lock is missing, unparseable, or does not carry "
            "the toolkit, the version cannot be resolved and K035 stays quiet: "
            "K003 reports the lock.  The floor applies whatever the dependency's "
            "source; a non-canonical source is also K008.\n"
            "\n"
            "**Fix:** clear any K001/K002 finding first (move the contract to "
            '``amends "@app-contract-toolkit/App.pkl"``), then bump the '
            "``@<version>`` in ``contract/PklProject`` to 1.0.0 or later, run "
            "``pkl project resolve`` to refresh the lock, and regenerate with "
            "the repo's own generate task (``uv run poe generate``).  The "
            "Renovate toolkit-bump PR does the bump and regeneration; it cannot "
            "do the App.pkl move.\n"
            "\n"
            "**Suppress** with ``// conformance: ignore[K035] <reason>`` on the "
            "``uri`` line (or the comment-only line directly above it) only "
            "while a tracked migration keeps the app on 0.x.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.GUIDE,
            target="programs/areas/contract-toolkit.prose.md",
        ),
    ),
    RuleDefinition(
        id="K036",
        canonical_reference=(
            "atlan-openapi-app pyproject.toml — `[tool.poe.tasks] generate.shell` is "
            "the standard task: `set -e`, pkl from `application_sdk.dev.pkl`, one "
            "eval of contract/app.pkl into the repo root, then the pinned ruff over "
            "app/generated. atlan-mysql-app and atlan-metabase-app carry the same "
            "lines. The source is application_sdk docs/guides/pkl-contracts.md (Step 3)."
        ),
        rule_interactions=(
            "A missing or empty task is K012's, never both. K037 covers a contract "
            "that turns part of the output off, and is usually why a task copies or "
            "keeps files by hand. A `sh contract/post-generate.sh` line is not "
            "reported: the SDK's own regeneration still runs that hook, so a task "
            "that skipped it would differ from CI. The hook goes by moving its steps "
            "into the contract, not by deleting the line."
        ),
        fix_locus=FixLocus.CONTRACT,
        scope=RuleScope.APP,
        name="NonStandardGenerateTask",
        tier=EnforcementTier.BLOCK,
        category="contract-toolkit",
        autofixable=True,
        since="0.70.0",
        orthogonal_gate="tests",
        rationale=(
            "atlan.yaml, app.yaml and app/generated/** must be exactly what `pkl "
            "eval contract/app.pkl` writes. CI regenerates them one way, with the "
            "SDK's pinned pkl and ruff; the fleet's generate tasks had grown dozens "
            "of others. A task that uses whatever pkl is on PATH, an unpinned ruff "
            "or none, copies files back selectively, or edits them after the eval, "
            "writes files CI then calls stale, and the developer has no local way to "
            "make them match. One without `set -e` ends with ruff's exit status, so "
            "a contract that no longer evaluates still reports success and the old "
            "files are committed as new (FND-6455, FND-6584). "
            "BLOCK from its first release, by owner decision: every app is moved to "
            "the standard task before the rule ships (FND-6583), so there is no "
            "backlog to warn about, and any difference is one a pull request adds. "
            "Customer impact: an app whose generate task hides a failed eval, or "
            "drops part of the output, ships a manifest or setup form that does not "
            "match its contract, and the customer meets it as a missing field or a "
            "workflow that fails to start."
        ),
        short_description=(
            "The `generate` poe task is not the standard one, so its output differs "
            "from what CI regenerates"
        ),
        full_description=(
            "``pyproject.toml`` defines a ``generate`` poe task that does not do "
            "what the SDK's standard task does:\n"
            "\n"
            ".. code-block:: toml\n"
            "\n"
            "    [tool.poe.tasks]\n"
            '    generate.shell = """\n'
            "      set -e\n"
            '      PKL="$(python -m application_sdk.dev.pkl path)"\n'
            '      "$PKL" eval --project-dir contract -m . contract/app.pkl\n'
            "      uvx ruff==<version> check --fix --quiet --force-exclude "
            "app/generated\n"
            "      uvx ruff==<version> format --force-exclude app/generated\n"
            '    """\n'
            "\n"
            "Commands are compared after normalisation, not as text.  Indentation, "
            "comments, quoting, the variable's name, option order, ``-q`` / "
            "``--quiet`` and a ``help`` entry do not matter.  Neither does which "
            "ruff version is pinned: it moves with the SDK, so any "
            "``uvx ruff==<version>`` passes.\n"
            "\n"
            "**What fires:** a missing step (no ``set -e``, pkl taken from PATH, "
            "ruff not pinned with ``==``), a second eval, an eval into another "
            "folder, and any other command, such as ``pkl project resolve``, "
            "``rm -rf app/generated``, a copy, or a script.  So do steps joined with "
            "``&&``: ``set -e`` ignores a failure in the middle of such a chain.  "
            "The task must be a ``shell`` task; ``cmd`` and ``sequence`` tasks, and "
            "keys such as ``deps``, ``cwd`` or ``ignore_fail``, fire.\n"
            "\n"
            "**What is allowed on top:** installing the app playground into "
            "``app/generated/frontend`` (``npm exec --yes -- "
            "@atlanhq/app-playground@<version> install-to "
            "app/generated/frontend/static``), because git ignores that folder.  "
            "The rule skips a repo without ``contract/app.pkl``.\n"
            "\n"
            "**Fix:** replace the task with the one in the SDK's "
            "``docs/guides/pkl-contracts.md`` (Step 3), run ``uv run poe generate`` "
            "and commit what changes.  Refresh the lock with ``pkl project resolve`` "
            "by hand when the toolkit pin changes; it does not belong in the task.  "
            "Nor does ``--ca-certificates``: behind a TLS-inspecting proxy, put the "
            "certificate in pkl's own ``cacerts`` directory instead.  "
            "Anything else the old task did to the files has to come from "
            "``contract/app.pkl``.\n"
            "\n"
            "**Suppress** with ``# conformance: ignore[K036] <reason>`` on the line "
            "that defines the task (or the line above), only while a tracked toolkit "
            "change is needed before the standard task can produce the files.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/contract-toolkit.prose.md",
        ),
    ),
    RuleDefinition(
        id="K037",
        canonical_reference=(
            "atlan-metabase-app contract/app.pkl — sets `emitAppYaml` to true and "
            "leaves `emitAtlanYaml` and `emitGeneratedArtifacts` out, so atlan.yaml, "
            "app.yaml and app/generated/ all come from the contract, and its "
            ".github/workflows/generated-freshness.yaml calls the SDK workflow "
            "without `check-freshness`."
        ),
        rule_interactions=(
            "Deleting the line makes the next generate overwrite the hand-written "
            "file, so first declare in the contract everything that file holds "
            "(deploy block, pools, entrypoints, metadata). K005 may already report "
            "the hand-written file's missing banner, and K029-K034 may read "
            "different values once the contract renders the deploy block."
        ),
        fix_locus=FixLocus.CONTRACT,
        scope=RuleScope.APP,
        name="GenerationOptOut",
        tier=EnforcementTier.BLOCK,
        category="contract-toolkit",
        # Not autofixable: what the hand-written file holds has to move into the
        # contract first, and only the app owner knows which values are meant.
        autofixable=False,
        since="0.70.0",
        orthogonal_gate="pkl-eval",
        rationale=(
            "`emitAtlanYaml = false` and its siblings make the contract stop "
            "writing a file the platform still reads, so the repo carries a "
            "hand-written copy. Nothing compares that copy with the contract: "
            "toolkit fixes do not reach it, and it drifts from the names, pools and "
            "entrypoints the contract declares. `check-freshness: false` has the "
            "same effect on every file at once, by turning off the only check that "
            "regenerates and compares (FND-6584). The toolkit can now express what "
            "the hand-written files held, so no app needs an opt-out. "
            "BLOCK from its first release, by owner decision: the remaining opt-outs "
            "are removed before the rule ships, so it only stops a new one. "
            "Customer impact: a hand-written atlan.yaml that has drifted deploys the "
            "app with the wrong pools, names or entrypoints, which the customer sees "
            "as a workflow that never starts or a tile that opens nothing."
        ),
        short_description=(
            "A contract or CI setting turns off generating, or checking, the "
            "contract's output"
        ),
        full_description=(
            "The repo opts out of having its generated files come from, or be "
            "compared with, the contract:\n"
            "\n"
            "* ``emitAtlanYaml = false``, ``emitAppYaml = false`` or "
            "``emitGeneratedArtifacts = false`` in any hand-written "
            "``contract/**/*.pkl``.\n"
            "* ``check-freshness: false`` passed to the SDK's "
            "``generated-freshness.yaml`` workflow.\n"
            "\n"
            "``true`` is the default and never fires, nor does a commented-out line "
            "or the word inside a string.\n"
            "\n"
            "**Fix (contract):** move what the hand-written file holds into "
            "``contract/app.pkl`` (``deploy``, ``pools``, ``entrypoints``, "
            "``metadata``, ``deploy.overrides`` for keys with no typed property), "
            "delete the line, and run ``uv run poe generate``.  Compare the "
            "generated file with the old one key by key: every difference must be "
            "one you mean to ship.\n"
            "\n"
            "**Fix (workflow):** remove the input, run ``uv run poe generate`` and "
            "commit what changes.\n"
            "\n"
            "**Suppress** with ``// conformance: ignore[K037] <reason>`` in the "
            "contract, or ``# conformance: ignore[K037] <reason>`` in the workflow, "
            "on the line or the line above, only while a tracked toolkit gap keeps "
            "the file hand-written.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.GUIDE,
            target="programs/areas/contract-toolkit.prose.md",
        ),
    ),
)
