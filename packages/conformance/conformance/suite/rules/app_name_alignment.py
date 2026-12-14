"""P074 AppNameNotDerived, and P025 AppNameContractCodeDrift, which it replaces.

P074 (FND-6324) checks every app name an app writes against the ADR-0026
derivation table. P025 is kept as a pointer to it (``superseded_by="P074"``):
its check now runs inside P074. What follows is P025's original rationale
(BLDX-1491), which still explains why the registered App name matters.

Three independent sources declare an app's name, and they drift silently:

1. **Code (authoritative):** the ``App`` subclass (or an SDK template subclass
   such as ``SqlMetadataExtractor``).  The SDK derives the name in
   ``App.__init_subclass__`` as ``cls.name or _pascal_to_kebab(cls.__name__)``,
   so an explicit ``name = "..."`` wins; otherwise the class name is kebab-cased.

2. **Contract (toolkit-owned):** ``atlan.yaml`` top-level ``name:`` — generated
   from ``contract/app.pkl`` ``name``.  This value becomes the
   ``ATLAN_APPLICATION_NAME`` env var at deploy and drives the task-queue prefix,
   ``workflow_type``, and log-identity tags.

3. **Env var:** ``ATLAN_APPLICATION_NAME=...``, committed in ``.env.example``,
   read at runtime into ``constants.APPLICATION_NAME`` (defaults silently to
   ``"default"`` when unset, which routes every artifact write to
   ``artifacts/apps/default/...``).

``poe generate`` only runs ``pkl eval`` and never imports app code, so the three
can drift silently.  When code and contract disagree, PR #2380 (BLDX-1491) fixed
the runtime symptom by having ``App.upload()`` prefer the class-derived
``_app_name`` over the env var.  This rule closes the static side: it catches the
drift in CI before the app ships.

The MSSQL incident: ``MSSQLMetadataExtractor(SqlMetadataExtractor)`` had no
explicit ``name``, so ``_app_name`` defaulted to ``mssql-metadata-extractor``
(kebab class name).  But ``atlan.yaml`` and ``.env.example`` said ``mssql``.
At runtime, ``App.upload()`` wrote to ``artifacts/apps/mssql-metadata-extractor/…``
while the publish path was derived from ``APPLICATION_NAME`` (``mssql``), causing
publish to find 0 files and the workflow to stall.

Scope
-----
``APP`` only: consumer apps have a contract and an ``atlan.yaml``; the SDK itself
does not.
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

RULES: tuple[RuleDefinition, ...] = (
    RuleDefinition(
        id="P025",
        canonical_reference=(
            "atlan-mysql-app app/mysql.py — `MySQLApp` declares `name: ClassVar[str] = "
            '"mysql"`, atlan.yaml carries `name: mysql` and .env.example sets '
            "`ATLAN_APPLICATION_NAME=mysql`, so the three sources this rule compares "
            "agree. The task queue and the artifact path are derived from that name, "
            "so any disagreement routes work to a queue no worker is listening on."
        ),
        scope=RuleScope.APP,
        name="AppNameContractCodeDrift",
        tier=EnforcementTier.BLOCK,
        category="app-name-alignment",
        autofixable=False,
        since="0.9.0",
        superseded_by="P074",
        rationale=(
            "Three independent sources declare an app's name: the App subclass "
            "(code, authoritative), atlan.yaml top-level name: (contract), and "
            "ATLAN_APPLICATION_NAME in .env.example (env).  When they diverge, "
            "extract and publish write/read at different artifact paths, leaving "
            "0 files for publish to find and stalling the workflow (BLDX-1491, "
            "observed in the MSSQL connector). "
            "Customer impact: the customer's crawl extracts successfully and then "
            "publishes nothing — zero assets appear in their catalog while the workflow "
            "stalls or reports progress, the same silent-zero-asset class P030 polices "
            "at the upload seam."
        ),
        short_description=(
            "Superseded by P074: app name in code, atlan.yaml, or .env.example do not agree"
        ),
        full_description=(
            "**Superseded by P074 AppNameNotDerived.** This check now runs inside "
            "P074, which compares every App class, `ATLAN_APPLICATION_NAME` and "
            "generated name with the marketplace name, bundles included. P025 no "
            "longer reports findings; the ID is kept so existing links resolve. "
            "Suppress P074, not P025.\n"
            "\n"
            "Three independent sources declare an app's name:\n"
            "\n"
            "1. **Code (authoritative):** the ``App`` subclass (or an SDK template"
            " subclass).  The SDK derives the name as"
            " ``cls.name or _pascal_to_kebab(cls.__name__)``: an explicit"
            ' ``name = "..."`` wins; otherwise the PascalCase class name is'
            " kebab-cased (``MSSQLMetadataExtractor`` → ``mssql-metadata-extractor``).\n"
            "\n"
            "2. **Contract:** ``atlan.yaml`` top-level ``name:`` (generated from"
            " ``contract/app.pkl``).  This value becomes ``ATLAN_APPLICATION_NAME``"
            " at deploy and drives the task-queue prefix, ``workflow_type``, and"
            " log-identity tags.\n"
            "\n"
            "3. **Env:** ``ATLAN_APPLICATION_NAME=...`` in ``.env.example``,"
            " read at runtime into ``constants.APPLICATION_NAME``"
            ' (defaults silently to ``"default"`` when unset).\n'
            "\n"
            "``poe generate`` runs ``pkl eval`` but never imports app code, so"
            " the three can drift silently.  Drift causes artifact-path"
            " mismatches: ``App.upload()`` writes to"
            " ``artifacts/apps/<code-name>/…`` while publish reads"
            " ``artifacts/apps/<contract-name>/…``, finding 0 files (BLDX-1491).\n"
            "\n"
            "**This rule checks (per repo):**\n"
            "\n"
            "* **Code vs contract:** the code-derived app name must equal the"
            " ``atlan.yaml`` top-level ``name:`` value.\n"
            "\n"
            "* **Code vs env:** the code-derived app name must equal"
            " ``ATLAN_APPLICATION_NAME`` in ``.env.example``.\n"
            "\n"
            "* **Non-literal ``name =``:** a class-level ``name = variable``"
            " that cannot be statically resolved is flagged as unverifiable.\n"
            "\n"
            "**No-op when:**\n"
            "\n"
            "* No App-family leaf class is found in the Python source (SDK repos,"
            " utility libraries).\n"
            "* No ``atlan.yaml`` and no ``.env.example`` are present (non-native-app"
            " repos).\n"
            "* Multiple App-family leaf classes with different names are found"
            " (bundle repos — handled by P016 instead).\n"
            "\n"
            "**Remediation**\n"
            "\n"
            "The code-derived name is the source of truth (mirrors"
            " ``AppRegistry.resolve_running_app_name`` from PR #2380).  To fix"
            " drift:\n"
            "\n"
            '1. Add an explicit ``name = \\"<intended-name>\\"`` class variable to the'
            " App subclass so the code name is unambiguous.\n"
            "\n"
            "2. Update ``contract/app.pkl`` ``name`` to match and re-run"
            " ``pkl eval`` (never hand-edit ``atlan.yaml`` — C002 catches stale"
            " generated artifacts).\n"
            "\n"
            "3. Update ``ATLAN_APPLICATION_NAME`` in ``.env.example`` to match"
            " the code name.\n"
            "\n"
            "P074 now reports this, so ``ignore[P025]`` suppresses nothing. An"
            " existing outlier suppresses with ``# conformance: ignore[P074]"
            " <M5 issue> <reason>`` on the App class definition line (or the"
            " comment-only line directly above it).\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.DECISION,
            target="app owner",
            note="align the contract and .env.example to the code name, or rename App.name with a legacy_workflow_types alias",
        ),
    ),
    RuleDefinition(
        id="P074",
        canonical_reference=(
            'atlan-metabase-app contract/app.pkl — `name = "metabase"` is the '
            "marketplace name, and every name it generates is derived from it: "
            "app/generated/manifest.json runs `metabase:extract-metadata` and "
            "`metabase:extract-lineage` under step name `metabase` on queue "
            "`atlan-metabase-{deployment_name}`, and `MetabaseApp` registers "
            "`metabase`."
        ),
        scope=RuleScope.APP,
        name="AppNameNotDerived",
        tier=EnforcementTier.BLOCK,
        category="app-name-alignment",
        autofixable=False,
        since="0.68.0",
        rationale=(
            "One app went by several names (Power BI: `powerbi`, `power-bi-app`, "
            "`powerbi-crawler`), and every reader kept its own hand-written map "
            "between them. When a map fell behind, something broke without an "
            "error: the run page showed 'No error logs available' for a blocked "
            "run (FND-6315), bundle apps' logs went missing (CNCT-129), and "
            "extract and publish read different object-store prefixes (BLDX-1491). "
            "ADR-0026 makes the marketplace name the one name an app declares and "
            "derives the rest. This rule blocks any name that is not the derived "
            "value, so no new divergence lands while the existing outliers switch "
            "over. Customer impact: a divergent name hides a run's logs from the "
            "customer, or publishes nothing while the run reports success."
        ),
        rule_interactions=(
            "P016 (blocking) keeps each tile equal to its `@entrypoint`, the other "
            "half of the tile rule. P074 replaces P025, K009, K013 and O005, which "
            "stay in the catalog as pointers. T016, T017, T024 and T025 check the "
            "e2e side of the same table."
        ),
        terminal_state=(
            "Zero findings. The only accepted suppressions are on the existing "
            "outliers ADR-0026 lists, each naming its switch-over issue (FND-6331 "
            "for Power BI, FND-6332 for the rest), and each removed in the release "
            "that switches the app over."
        ),
        short_description=(
            "An app name is not the value derived from the marketplace name (ADR-0026)"
        ),
        full_description=(
            "`app` is the marketplace name: the top-level `name` in "
            "`contract/app.pkl`, or `atlan.yaml`'s `name` when there is no contract "
            "(or it sets no literal name). `atlan.yaml` is generated from the "
            "contract, so a stale one never decides the comparison. Every other app name is derived from it "
            "([ADR-0026](https://github.com/atlanhq/application-sdk/blob/main/docs/adr/"
            "0026-app-names-derive-from-the-marketplace-name.md)). This rule checks "
            "every name the repo commits against that table:\n"
            "\n"
            "| Name | Must be | Read from |\n"
            "| --- | --- | --- |\n"
            "| Marketplace name | plain lowercase-hyphenated, no `atlan-` prefix, "
            "no `-app` suffix | `contract/app.pkl`, else `atlan.yaml` |\n"
            "| `atlan.yaml` `name` | the contract's name, when there is a contract "
            "| `atlan.yaml` (it is generated from the contract) |\n"
            "| Registered App name | `{app}` | every leaf App class (`name`, or the "
            "kebab-cased class name when unset) |\n"
            "| Workflow type | `{app}` or `{app}:{entrypoint}`, or one of the seven "
            "system types | the app's own nodes in `app/generated/**/manifest.json` |\n"
            "| Step name (`app_name`) | `{app}` in a one-tile app; `{app}-{tile}` in "
            "a multi-tile app, or `{app}` for a tile named after the app | the "
            "app's own nodes |\n"
            "| Task queue | `atlan-{app}-{deployment}` | the app's own nodes |\n"
            "| `ATLAN_APPLICATION_NAME` | unset, or `{app}` | `.env.example`, "
            "`Dockerfile`, `.github/workflows/tests.yaml` |\n"
            "| Tests workflow `app-name` | `{app}` | `.github/workflows/tests.yaml` |\n"
            "\n"
            "A node is another app's when it runs on a system app's queue "
            "(`atlan-publish-…`, `atlan-query-intelligence-…`, `atlan-bridge-…`, …), runs a "
            "toolkit-owned workflow, or is an Automation Engine node. Its names are "
            "that app's, so only its step name is checked: it must be the app that "
            "runs it (formerly K013).\n"
            "\n"
            "The system workflow types `PublishWorkflow`, `QueryIntelligenceWorkflow`, "
            "`LineageWorkflow`, `KeifuWorkflow`, `NotificationWorkflow`, "
            "`PowerQueryParserApp` and `PopularityWorkflow` are the only fixed "
            "exemptions (ADR-0026 rule 5), each for the system app that owns it.\n"
            "\n"
            "It also fails:\n"
            "\n"
            "* a single-brace placeholder (`{app_name}`, `{name}`, …) left unrendered "
            "in a generated artifact (formerly K009);\n"
            "* a plain Python string literal that freezes `{app_name}` (formerly "
            "O005);\n"
            "* a log call that passes `app_name` itself, as a keyword, in `extra=`, "
            "or through `bind()`: the framework stamps it (ADR-0026 rule 3).\n"
            "\n"
            "Every message names the canonical value.\n"
            "\n"
            "**Where it reports.** Contract-derived names (the marketplace name and "
            "every manifest finding) are reported on `contract/app.pkl`'s top-level "
            "`name =` line, because the manifest is a `pkl eval` output and JSON has "
            "no comment syntax. The others are reported on the line that sets the "
            "value.\n"
            "\n"
            '**Not checked yet.** Names built by hand in app code (`f"atlan-'
            '{app}-…"`, `artifacts/apps/<name>/` literals) are left to FND-6319, '
            "which adds the SDK module that derives them. Until then a literal "
            "check cannot tell another app's legitimate prefix (publish's state "
            "prefix, a per-connector configmap) from drift. A previous name "
            "declared for a switch-over release (FND-6317) is not recognised yet; "
            "an app switching over keeps its suppression until that release.\n"
            "\n"
            "**Fix.** Set the name in `contract/app.pkl` (or the App class, or the "
            "env file) to the derived value and regenerate with `pkl eval -m . "
            "contract/app.pkl`. An existing app renames in one pinned switch-over "
            "release (ADR-0026 rule 6).\n"
            "\n"
            "**Suppression.** Only the existing outliers may suppress this rule, "
            "with a reason that names their switch-over issue: FND-6331 for Power "
            "BI, FND-6332 for every other outlier. On the contract: "
            "`// conformance: ignore[P074] FND-6332 <reason>` above the `name =` "
            "line. Elsewhere: `# conformance: ignore[P074] FND-6332 <reason>` above "
            "the line. A new app, or a new divergent name, never gets a "
            "suppression.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.DECISION,
            target="app owner",
            note=(
                "set every name to the value ADR-0026 derives from the marketplace "
                "name; an existing app renames in one pinned switch-over release "
                "and is suppressed (naming FND-6331 or FND-6332) until then"
            ),
        ),
    ),
)
