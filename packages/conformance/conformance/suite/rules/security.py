"""Security / secret-hygiene rule definitions (S-series).

A deterministic baseline for handling sensitive data consistently (BLDX-1419):
apps must never hardcode credentials and must resolve secrets through the SDK's
supported mechanism (``application_sdk.credentials`` /
``application_sdk.infrastructure.secrets``) rather than reading them straight
from the process environment.

The issue's third clause — *no credentials in logs* — is already enforced by
``L010 CredentialInLogOutput`` (BLOCK, scope=both, category=security); per the
rule-id non-duplication policy the S-series does **not** restate it.

``S003`` covers the one place a resolved secret is stored without anyone writing
a log line: Temporal workflow history, which keeps every task input and result.

Rule-id stability (non-migration policy)
----------------------------------------
S-ids are a permanent public contract: each is exposed in SARIF ``help_uri`` and
referenced by inline ``# conformance: ignore[Sxxx]`` suppressions across the
fleet.  An S-id therefore **never migrates and never changes**.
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
        id="S001",
        canonical_reference=(
            "atlan-metabase-app app/credentials.py — the typed `MetabaseCredential` "
            'defaults `password` to "", and its values arrive at runtime: '
            "app/connector.py `extract_metadata` routes the input through the SDK's "
            "`route_credentials` into a credential ref or an inline dict. No string "
            "literal is assigned to a credential-named variable in any shipped app/ module of "
            "the three reference apps."
        ),
        scope=RuleScope.BOTH,
        name="HardcodedCredential",
        tier=EnforcementTier.WARN,
        category="credential-storage",
        autofixable=False,
        since="0.4.0",
        rationale=(
            "A credential baked into source is committed to version control in plaintext, "
            "shared with everyone who can read the repo, survives rotation, and cannot be "
            "scoped or revoked per-deployment. Secrets must be resolved at runtime through "
            "the SDK secret store, never embedded in the code that ships them."
        ),
        short_description=(
            "String literal assigned to a credential-named variable/argument — a hardcoded secret"
        ),
        full_description=(
            "A non-empty string literal is assigned to (or passed as) a target whose\n"
            "name marks it a credential value (``password``, ``api_key``, ``secret``,\n"
            "``access_key``, ``client_secret``, ``token``, …).  Hardcoded credentials\n"
            "are committed in plaintext and cannot be rotated or scoped per deployment.\n"
            "\n"
            "Before choosing a fix, check whether the literal is an actual credential. A\n"
            'non-secret value — an absence sentinel (``"None"``) or a mode/scheme marker\n'
            "that tells other code which auth path is active — is not a credential: keep the\n"
            "value and suppress the finding with a reason naming what the literal is.\n"
            "Changing it changes what auth code sees at runtime. For an actual credential,\n"
            "resolve it at runtime via ``context.resolve_credential(ref)`` / a\n"
            "``CredentialRef`` (``application_sdk.credentials``) or the ``SecretStore``\n"
            "protocol (``application_sdk.infrastructure.secrets``).\n"
            "\n"
            "Not auto-applied: either fix changes where a credential comes from or what an\n"
            "auth value holds, and no gate proves the replacement still authenticates. The\n"
            "remediation lane routes S001 findings to a person (``security.prose.md``).\n"
            "\n"
            "The check is deliberately conservative: empty strings, ``Field(default=…)``\n"
            'declarations, format/URL templates (``"...{password}..."``), values that are\n'
            "themselves SCREAMING_SNAKE env-var-name references, message tables (a dict of\n"
            "two or more SCREAMING_SNAKE code keys whose every value is a help-text sentence:\n"
            "six or more words ending in ``.``/``!``/``?`` with at least two common English\n"
            "stopwords, and no PEM block, auth-scheme value or token-shaped word such as\n"
            "``ghp_…``/``sk_…``/``AKIA…``), field-name alias maps (a dict\n"
            "or ``dict(...)`` whose every value is a known provider credential field name,\n"
            'such as ``{"password": "aws_secret_access_key", "username": "aws_access_key_id"}``),\n'
            "and ``Enum`` members are not flagged.  Outside those two dict shapes, a sentence\n"
            "or a field-name-shaped value is still flagged.  A reviewed exception is\n"
            "suppressed inline with a justification:\n"
            "``# conformance: ignore[S001] <reason>`` (BLDX-1419).\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.GUIDE,
            target="programs/areas/security.prose.md",
        ),
    ),
    RuleDefinition(
        id="S002",
        canonical_reference=(
            "atlan-metabase-app app/connector.py — `extract_metadata` routes the input "
            "to a `CredentialRef` through the SDK's `route_credentials` (`credential_guid` "
            "or agent `agent_json`), and `_build_client` fetches the secret with "
            "`self.context.resolve_credential_raw_or_inline` and hands it to "
            "app/credentials.py `parse_metabase_credentials` for the typed "
            "MetabaseCredential the API client consumes. No "
            "credential-named environment variable is read in either module — resolution "
            "through the seam is what correct looks like, not a justified read."
        ),
        terminal_state=(
            "Zero findings, reached by resolving the secret through CredentialRef / the "
            "SecretStore protocol rather than reading it from the environment. S002 "
            "flags reads only — a credential-named `os.getenv` / `os.environ[...]` / "
            "`.get` / `.pop` — so only a read can be licensed; a directive over an "
            "`os.environ[x] = v` write is inert, because the detector never emits there. "
            "A justified inline `# conformance: ignore[S002] <reason>` IS the correct "
            "end state for one kind of read: platform / transport self-auth the SDK "
            "exposes no secret-store seam for — an `ATLAN_*` token the app uses to call "
            "Atlan itself at process startup, injected into the pod environment before "
            "any credential context exists — or a deployment secret the platform injects "
            "into the pod environment (an ``atlan.yaml`` secret mapping or a chart-mounted "
            "secret) that no SecretStore the app uses is populated with. Naming 'platform self-auth' is not "
            "sufficient on its own: the reason must name the specific value and the "
            "specific SDK function or seam that cannot supply it, so the suppression "
            "can be retired when that seam ships (BLDX-1419). A read that could go "
            "through credential resolution is never terminal — route it through the "
            "seam instead."
        ),
        scope=RuleScope.APP,
        name="RawEnvCredentialAccess",
        tier=EnforcementTier.WARN,
        category="credential-resolution",
        autofixable=False,
        since="0.4.0",
        rationale=(
            "Reading a credential straight from os.environ bypasses the SDK's secret-store "
            "seam: there is no central audit of which secrets an app consumes, no typed "
            "CredentialRef contract, and no Dapr-backed resolution. Apps must resolve secrets "
            "through the SDK mechanism so credential handling stays uniform and auditable."
        ),
        short_description=(
            "Credential-named environment variable read directly via os.getenv/os.environ"
        ),
        full_description=(
            "Application code reads a credential-named environment variable directly\n"
            '(``os.getenv("...SECRET")``, ``os.environ["...TOKEN"]``,\n'
            '``os.environ.get("...API_KEY")``) instead of resolving it through the SDK\n'
            "secret store.  Raw env reads bypass the typed ``CredentialRef`` contract and\n"
            "the Dapr-backed ``SecretStore`` (``application_sdk.infrastructure.secrets``),\n"
            "so there is no central record of which secrets an app consumes.\n"
            "\n"
            "This rule is **app-scoped**: the SDK itself is the *provider* of the seam —\n"
            "``EnvironmentSecretStore`` legitimately reads ``os.environ`` — so it never\n"
            "fires on the SDK.  Environment *writes* (``os.environ[x] = v``), endpoint URLs\n"
            "(``..._TOKEN_URL``), public identifiers (``..._ACCESS_KEY_ID``), store-name\n"
            "reads (``SECRET_STORE_NAME``), dev harnesses (``run_dev*.py``, ``scripts/``) and\n"
            "standalone utility scripts (a repo-root module other than ``main.py`` with its\n"
            'own ``if __name__ == "__main__":`` block — images never ship them) are not\n'
            "flagged.  A reviewed exception — e.g. platform self-auth, or a deployment secret\n"
            "the platform injects into the pod environment, with no SDK seam — is suppressed\n"
            "inline: ``# conformance: ignore[S002] <reason>`` (BLDX-1419).\n"
            "\n"
            "Not auto-applied: moving a read onto the seam changes where a production\n"
            "secret comes from, and no gate proves the store holds it under that name. The\n"
            "remediation lane routes S002 findings to a person (``security.prose.md``).\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.GUIDE,
            target="programs/areas/security.prose.md",
        ),
    ),
    RuleDefinition(
        id="S003",
        canonical_reference=(
            "atlan-metabase-app app/contracts.py — the task inputs `FetchInput`, "
            "`FilterInput`, `FetchDetailInput` and `ProcessInput` each declare "
            "`credential_ref: CredentialRef | None`, and no contract in the file has a "
            "password, secret, token or API-key field. The secret is read inside the "
            "task that needs it: app/connector.py `_build_client` calls "
            "`self.context.resolve_credential_raw_or_inline` and keeps the result in the "
            "client it builds, never in a task output."
        ),
        rule_interactions=(
            "B005 + ledger-guard bound the fix for a field already recorded in the "
            "contract ledger: deleting it in one step is a non-additive change and "
            "fires B005 at BLOCK tier. Retire it through the ledger's active -> "
            "deprecated -> sunset route, and stop populating it in the same change so "
            "the secret stops reaching history before the field is gone. P053 owns how "
            "the reference is built (`route_credentials`); S003 only says the secret "
            "must not travel with it."
        ),
        terminal_state=(
            "Zero findings, reached by carrying a CredentialRef (or credential_guid) "
            "and resolving inside each task. A justified inline "
            "`# conformance: ignore[S003] <reason>` is the correct end state for one "
            "case only: the name matches but the value is not a secret — a resource "
            "id or cursor the source API calls a token or key — and the reason names "
            "what the value is and which API issues it. A suppression over a real "
            "secret is never terminal, whatever the reason says."
        ),
        scope=RuleScope.BOTH,
        name="CredentialInTaskPayload",
        tier=EnforcementTier.WARN,
        category="credential-payload",
        autofixable=False,
        since="0.64.0",
        rationale=(
            "Temporal records every task input and every task result in workflow history "
            "so it can replay a run, and the SDK installs no payload encryption. A secret "
            "that crosses a task boundary is therefore stored in plaintext for the whole "
            "retention period, readable by anyone who can read the run, with no log line "
            "written and nothing for a log scanner to catch. Customer impact: the stored "
            "value is the customer's own source-system credential or Atlan API token; "
            "rotating it does not help while the app still passes it, because the next run "
            "writes the new value into history again."
        ),
        short_description=(
            "Credential value declared on a task Input/Output contract, or returned by a "
            "task from credential resolution — stored in Temporal workflow history"
        ),
        full_description=(
            "A resolved credential crosses a ``@task`` boundary, so Temporal writes it\n"
            "into workflow history.\n"
            "\n"
            "Two shapes fire, and the finding says which:\n"
            "\n"
            "* **field** — an ``Input`` / ``Output`` contract declares a field whose name\n"
            "  marks it a credential value (``password``, ``client_secret``,\n"
            "  ``atlan_api_key``, ``token``, …) and whose type can hold one;\n"
            "* **return** — a ``@task`` puts what a credential-resolution call gave it\n"
            "  into its result. The call is one of the SDK's (``resolve_credential``,\n"
            "  ``resolve_credential_raw``, ``resolve_credential_raw_or_inline``,\n"
            "  ``resolve_raw``, ``get_credentials``, ``get_secret``) or an app helper\n"
            "  named like one (``_resolve_credentials``, ``get_creds``). A\n"
            '  ``get_secret("<name>")`` call with a literal name is followed only when\n'
            "  the name is credential-like. What fires is\n"
            "  the whole object (``return creds``, ``Output(auth=creds)``, ``**creds``,\n"
            "  ``creds.model_dump()``, ``cred.to_headers()``, or the call itself:\n"
            "  ``Output(value=await self.context.resolve_credential_raw(ref))``), a\n"
            "  credential-named key\n"
            '  of it (``creds["api_key"]``, ``creds.get("password")``,\n'
            '  ``creds.password``, ``creds["extra"]["client_secret"]``) or its nested\n'
            '  ``extra`` section (``creds["extra"]``), whatever the output field is\n'
            "  called.\n"
            "\n"
            "Pass the reference instead and resolve inside each task that needs the\n"
            "secret:\n"
            "\n"
            ".. code-block:: python\n"
            "\n"
            "    class FetchInput(Input):\n"
            "        credential_ref: CredentialRef | None = None\n"
            "\n"
            "    @task(timeout_seconds=600)\n"
            "    async def fetch(self, input: FetchInput) -> FetchOutput:\n"
            "        creds = await self.context.resolve_credential_raw(input.credential_ref)\n"
            "        client = build_client(creds)  # the secret stays inside this task\n"
            "\n"
            "A task that also supports the local-dev inline channel reads both with\n"
            "``resolve_credential_raw_or_inline(ref, inline)``.\n"
            "\n"
            "A ``setup`` task that resolves once and hands the values to later tasks is\n"
            "the usual way this arrives; it saves a lookup per task and stores the secret\n"
            "once per task it is handed to. An app that calls Atlan itself resolves its\n"
            "Atlan token the same way, through ``AtlanClientMixin`` in\n"
            "``application_sdk.credentials.atlan_client``.\n"
            "\n"
            "Not flagged:\n"
            "\n"
            "* a field typed ``CredentialRef`` or ``AgentCredentialSpec``, and\n"
            "  ``credential_guid``. ``CredentialMap`` and ``InlineCredentials`` are\n"
            "  not safe types: they hold plaintext values, so a credential-named field\n"
            "  of either type fires unless it is the inline channel below;\n"
            "* a field typed ``SecretStr`` / ``SecretBytes``, which is stored as a mask;\n"
            "* the SDK's inline channel fields ``credentials`` and\n"
            "  ``inline_credentials`` on an ``Input`` — the local-dev and test path.\n"
            "  ``/workflows/v1/start`` strips ``credentials`` from the entry-point\n"
            "  body and a task's ``inline_credentials`` is filled only from it, so a\n"
            "  deployed run leaves both empty; only an in-process caller (an\n"
            "  ``AppExecutor`` test) puts a value there. ``inline_credentials`` on the\n"
            "  input of an ``@entrypoint`` in the same file is flagged, because\n"
            "  ``/start`` does not strip that name. Either name on an ``Output`` is\n"
            "  flagged: a resolved credential reaches a task input only through the\n"
            "  output of the task that resolved it;\n"
            "* a field that cannot hold a secret string (``has_password: bool``,\n"
            "  ``auth_token: Literal[...]``, ``private_key: Path``), and a container\n"
            "  of safe types (``dict[str, CredentialRef]``, ``list[SecretStr]``);\n"
            "* a ``<word>_token`` field whose word is not an auth word — a paging\n"
            "  cursor or resource id a source API calls a token (``next_page_token``,\n"
            "  ``workspace_token``). The auth words are L010's list (``access``,\n"
            "  ``api``, ``auth``, ``bearer``, ``refresh``, ``session``, …);\n"
            '* a non-secret key of the resolved object (``creds["host"]``);\n'
            "* a credential handed to a function or method call, or only tested\n"
            "  (``return await self._fetch(creds)``, ``Output(found=bool(creds))``).\n"
            "  A CapWords callee is read as a constructor, so ``Wrapper(creds)`` in\n"
            "  the result does fire;\n"
            "* a helper that says it returns a cleaned copy\n"
            "  (``get_masked_credentials``).\n"
            "\n"
            "Limits: the check is per-file and name-based. It reads classes that list\n"
            "``Input`` / ``Output`` directly as a base, so a secret inside a nested model\n"
            "or under an unrelated field name is not a field finding. The return shape\n"
            "follows a resolution call in the ``return`` expression, or a local bound\n"
            "straight from one: a value first\n"
            "copied into another local, stored on ``self``, or passed to a helper that\n"
            "builds the result is not followed. A reviewed exception is suppressed\n"
            "inline: ``# conformance: ignore[S003] <reason>``.\n"
            "\n"
            "Not auto-applied: moving resolution into each task changes what every task\n"
            "receives and where the secret is read, and no gate proves the task still\n"
            "authenticates. The remediation lane routes S003 findings to a person\n"
            "(``security.prose.md``).\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.GUIDE,
            target="programs/areas/security.prose.md",
        ),
    ),
)
