"""Meta-tests for the S-series security / secret-hygiene checks (S001, S002, S003).

These checks fan out across the fleet — a buggy check false-positives across
hundreds of apps and triggers spurious remediations.  So each rule is tested to
fire *exactly* when it should and stay silent otherwise, and the false-positive
traps surfaced by the consumer survey (BLDX-1419) are pinned as explicit
must-not-flag cases: ``os.environ[...] =`` writes, ``*_ACCESS_KEY_ID`` public ids,
``*_TOKEN_URL`` endpoints, ``SECRET_STORE_NAME`` reads, and env-var-name string
references stored under a credential-named key.
"""

from __future__ import annotations

from pathlib import Path

import msgspec

from conformance.suite.checks.security import discover, main, scan_text
from conformance.suite.checks.security._secret_names import is_credential_value_name
from conformance.suite.rules import get_rule
from conformance.suite.schema import SarifReport, derive_disposition
from conformance.suite.schema.disposition import Disposition, EnforcementTier, RuleScope
from conformance.suite.schema.findings import Finding


def _ids(src: str) -> list[str]:
    return [f.rule_id for f in scan_text(src, "x.py")]


# ── credential-name predicate (the shared heuristic; oracle = the survey) ────────

_MUST_FLAG_NAMES = [
    "password",
    "client_secret",
    "api_key",
    "ATLAN_API_KEY",
    "ATLAN_BEARER_TOKEN",
    "ATLAN_AUTH_CLIENT_SECRET",
    "AE_TOKEN",
    "AZURE_STORAGE_ACCESS_KEY",
    "AWS_SECRET_ACCESS_KEY",
    "PHOENIX_API_KEY",
    "LD_API_KEY",
]

_MUST_NOT_FLAG_NAMES = [
    "AWS_ACCESS_KEY_ID",  # public identifier, not the secret
    "OAUTH_TOKEN_URL",  # endpoint, not the secret
    "SECRET_STORE_NAME",  # store name, not the secret
    "token_name",  # label
    "ATLAN_BASE_URL",  # config
    "partition_key",  # not a credential token
    "sort_key",
    "user_id",
    "next_page",
]


def test_predicate_flags_survey_secret_names() -> None:
    assert [n for n in _MUST_FLAG_NAMES if not is_credential_value_name(n)] == []


def test_predicate_ignores_labels_and_non_secrets() -> None:
    assert [n for n in _MUST_NOT_FLAG_NAMES if is_credential_value_name(n)] == []


# ── S001 HardcodedCredential ─────────────────────────────────────────────────────


def test_s001_fires_on_assignment() -> None:
    findings = scan_text('password = "hunter2"\n', "x.py")
    assert [f.rule_id for f in findings] == ["S001"]
    assert findings[0].line == 1


def test_s001_fires_on_annotated_assignment() -> None:
    assert _ids('api_key: str = "sk-live-abc123"\n') == ["S001"]


def test_s001_fires_on_keyword_argument() -> None:
    assert _ids('connect(token="abc123def")\n') == ["S001"]


def test_s001_fires_on_dict_value() -> None:
    assert _ids('cfg = {"password": "hunter2"}\n') == ["S001"]


def test_s001_silent_on_empty_string() -> None:
    assert _ids('password = ""\n') == []


def test_s001_silent_on_field_default_call() -> None:
    # value is a Call (Field(default="")), not a literal
    assert _ids('password: str = Field(default="")\n') == []


def test_s001_silent_on_url_template_placeholder() -> None:
    assert _ids('secret = "prefix-{value}-suffix"\n') == []


def test_s001_silent_on_env_var_name_reference() -> None:
    # storing an env-var NAME under a credential-named key is a reference, not a secret
    assert _ids('client_secret = "ATLAN_OAUTH2_CLIENT_SECRET"\n') == []
    assert _ids('cfg = {"client_secret": "ATLAN_OAUTH2_CLIENT_SECRET"}\n') == []


def test_s001_silent_on_prose_value() -> None:
    src = (
        "_SUGGESTED_ACTIONS = {\n"
        '    "AUTH_NO_CREDENTIALS": ("Select a credential on the workflow\'s Credential step."),\n'
        '    "AUTH_INVALID_CREDENTIALS": (\n'
        '        "Check the access key, secret key and region on the configured credential."\n'
        "    ),\n"
        "}\n"
    )
    assert _ids(src) == []


def test_s001_silent_on_credential_name_alias_map() -> None:
    src = (
        "_LEGACY_ALIASES = {\n"
        '    "username": "aws_access_key_id",\n'
        '    "password": "aws_secret_access_key",\n'
        '    "accountid": "aws_account_id",\n'
        "}\n"
    )
    assert _ids(src) == []
    assert (
        _ids(
            'aliases = dict(username="aws_access_key_id", '
            'password="aws_secret_access_key")\n'
        )
        == []
    )


def test_s001_still_fires_on_real_secret_literals() -> None:
    assert _ids('cfg = {"password": "hunter2"}\n') == ["S001"]
    assert _ids('password = "s3cr3t_Value"\n') == ["S001"]


def test_s001_still_fires_on_whitespace_bearing_secrets() -> None:
    assert _ids('private_key = "-----BEGIN RSA PRIVATE KEY-----\\nMIIEow..."\n') == [
        "S001"
    ]
    assert _ids('private_key = "-----BEGIN PRIVATE KEY----- MIIEvQ. Ends here."\n') == [
        "S001"
    ]
    assert _ids('cfg = {"token": "Bearer eyJhbGciOiJIUzI1NiJ9.e30.abc"}\n') == ["S001"]
    assert _ids('api_key = "Basic dXNlcjpwYXNz"\n') == ["S001"]
    assert _ids('password = "correct horse battery staple"\n') == ["S001"]
    assert _ids('password = "Let me in now!"\n') == ["S001"]
    assert _ids('connect(password="Summer is here 2024!")\n') == ["S001"]
    assert _ids('cfg = {"password": "correct horse battery staple"}\n') == ["S001"]
    assert _ids('password = "Let me in right now please!"\n') == ["S001"]
    assert _ids('password = "correct horse battery staple glue lamp."\n') == ["S001"]
    assert _ids('cfg = {"password": "this is my very secret password."}\n') == ["S001"]
    assert _ids('connect(password="Summer is here and it is 2024!")\n') == ["S001"]
    assert _ids('password = "Enter the password for the service account."\n') == [
        "S001"
    ]
    src = (
        "DATABASE = {\n"
        '    "USER": "admin",\n'
        '    "PASSWORD": "correct horse battery staple glue lamp.",\n'
        "}\n"
    )
    assert _ids(src) == ["S001"]


def test_s001_message_table_does_not_hide_secrets() -> None:
    help_text = "Check the access key and region on the configured credential."
    for value in (
        "Use ghp_AbC123dEf456GhI789 to call the API on the server.",
        "The key sk_live_abcdef123456 is the one to use for the API.",
        " Bearer eyJhbGciOiJIUzI1NiJ9.e30.abc is the token for the API.",
        "correct horse battery staple glue lamp.",
        "Let me in right now please!",
        "Use `ghp_abcdefghijklmnopqrst` to call the API on the server.",
        "Set the header to key:ghp_abcdefghijklmnopqrst for the API.",
    ):
        src = (
            "_SUGGESTED_ACTIONS = {\n"
            f'    "AUTH_INVALID_CREDENTIALS": "{help_text}",\n'
            f'    "AUTH_TOKEN": "{value}",\n'
            "}\n"
        )
        assert _ids(src) == ["S001", "S001"], value
    src = (
        "SETTINGS = {\n"
        '    "DB_PASSWORD": "correct horse battery staple glue lamp.",\n'
        '    "ADMIN_PASSWORD": "Let me in right now please!",\n'
        "}\n"
    )
    assert _ids(src) == ["S001", "S001"]


def test_s001_still_fires_on_credential_name_shaped_weak_defaults() -> None:
    assert _ids('db_password = "secret"\n') == ["S001"]
    assert _ids('cfg = {"password": "secret"}\n') == ["S001"]
    assert _ids('cfg = {"password": "api_key"}\n') == ["S001"]
    assert _ids('password = "aws_secret_access_key"\n') == ["S001"]
    src = (
        'cfg = {\n    "username": "aws_access_key_id",\n    "password": "hunter2",\n}\n'
    )
    assert _ids(src) == ["S001"]
    assert _ids('cfg = {"username": "svc_user", "password": "admin_password"}\n') == [
        "S001"
    ]
    assert _ids(
        'cfg = {"client_id": "my_app", "client_secret": "abc123_def456"}\n'
    ) == ["S001"]
    assert _ids('cfg = {"password": "my_secret", "api_key": "test_token"}\n') == [
        "S001",
        "S001",
    ]
    assert _ids('cfg = {"password": "default_password", "token": "dev_token"}\n') == [
        "S001",
        "S001",
    ]
    assert _ids('cfg = {"user": "svc_id", "password": "admin_db_password"}\n') == [
        "S001"
    ]


def test_s001_silent_on_enum_member() -> None:
    src = (
        "from enum import Enum\n"
        "class CredField(Enum):\n"
        '    PASSWORD = "password"\n'
        '    TOKEN = "token"\n'
    )
    assert _ids(src) == []


def test_s001_silent_on_non_credential_name() -> None:
    assert _ids('username = "admin"\n') == []


def test_s001_fires_on_attribute_assignment() -> None:
    # self.password = "..." in __init__ methods / settings classes
    src = 'class Client:\n    def __init__(self) -> None:\n        self.password = "hunter2"\n'
    assert _ids(src) == ["S001"]


def test_s001_fires_on_subscript_assignment() -> None:
    # cfg["password"] = "..." — item assignment, not a dict literal
    assert _ids('cfg["password"] = "hunter2"\n') == ["S001"]


def test_s001_suppressed_by_directive_line_above() -> None:
    src = (
        "# conformance: ignore[S001] fixture password for a local-only sample\n"
        'password = "hunter2"\n'
    )
    findings = scan_text(src, "x.py")
    assert len(findings) == 1
    assert findings[0].suppressed is True
    assert "fixture" in (findings[0].suppression_justification or "")


def test_s001_suppressed_by_trailing_directive() -> None:
    src = 'password = "hunter2"  # conformance: ignore[S001] local sample\n'
    assert scan_text(src, "x.py")[0].suppressed is True


def test_s001_is_warn_tier() -> None:
    assert get_rule("S001").tier is EnforcementTier.WARN


def test_s001_is_both_scoped() -> None:
    assert get_rule("S001").scope is RuleScope.BOTH


# ── S002 RawEnvCredentialAccess ──────────────────────────────────────────────────


def test_s002_fires_on_getenv() -> None:
    findings = scan_text('import os\nk = os.getenv("ATLAN_API_KEY")\n', "x.py")
    assert [f.rule_id for f in findings] == ["S002"]
    assert findings[0].line == 2


def test_s002_fires_on_environ_subscript() -> None:
    assert _ids('import os\nk = os.environ["AWS_SECRET_ACCESS_KEY"]\n') == ["S002"]


def test_s002_fires_on_environ_get() -> None:
    assert _ids('import os\nk = os.environ.get("AE_TOKEN")\n') == ["S002"]


def test_s002_fires_on_environ_pop() -> None:
    # pop still returns (and exposes) the value, so it counts as a read
    assert _ids('import os\nk = os.environ.pop("ATLAN_API_KEY")\n') == ["S002"]


def test_s002_fires_on_aliased_os_import() -> None:
    assert _ids('import os as o\nk = o.getenv("PHOENIX_API_KEY")\n') == ["S002"]


def test_s002_fires_on_from_import_getenv() -> None:
    assert _ids('from os import getenv\nk = getenv("LD_API_KEY")\n') == ["S002"]


def test_s002_fires_on_from_import_environ() -> None:
    assert _ids('from os import environ\nk = environ["ATLAN_BEARER_TOKEN"]\n') == [
        "S002"
    ]


def test_s002_silent_on_access_key_id() -> None:
    assert _ids('import os\nk = os.getenv("AWS_ACCESS_KEY_ID")\n') == []


def test_s002_silent_on_token_url() -> None:
    assert _ids('import os\nk = os.getenv("OAUTH_TOKEN_URL")\n') == []


def test_s002_silent_on_secret_store_name() -> None:
    assert _ids('import os\nk = os.environ.get("SECRET_STORE_NAME")\n') == []


def test_s002_silent_on_environ_write() -> None:
    # writing into os.environ (e.g. the boto3 env-bridge) is not a read
    assert _ids('import os\nos.environ["AWS_SECRET_ACCESS_KEY"] = v\n') == []


def test_s002_silent_on_dynamic_key() -> None:
    assert _ids("import os\nk = os.getenv(name)\n") == []


def test_s002_silent_on_non_credential_env() -> None:
    assert _ids('import os\nk = os.getenv("ATLAN_BASE_URL")\n') == []


def test_s002_suppressed_by_directive_line_above() -> None:
    src = (
        "import os\n"
        "# conformance: ignore[S002] platform self-auth — no SDK secret-store seam\n"
        'token = os.getenv("ATLAN_API_KEY")\n'
    )
    findings = scan_text(src, "x.py")
    assert len(findings) == 1
    assert findings[0].suppressed is True
    assert "self-auth" in (findings[0].suppression_justification or "")


def test_s002_is_warn_tier() -> None:
    assert get_rule("S002").tier is EnforcementTier.WARN


def test_s002_is_app_scoped() -> None:
    # SDK is the provider of the secret-store seam, so S002 never fires on it.
    assert get_rule("S002").scope is RuleScope.APP


# ── discovery: dev-harness exclusions ────────────────────────────────────────────


def test_discover_excludes_run_dev_and_scripts(tmp_path: Path) -> None:
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "client.py").write_text("x = 1\n")
    (tmp_path / "app" / "run_dev.py").write_text("x = 1\n")
    (tmp_path / "run_dev_combined.py").write_text("x = 1\n")
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "seed.py").write_text("x = 1\n")
    found = {p.relative_to(tmp_path).as_posix() for p in discover(tmp_path)}
    assert found == {"app/client.py"}


# ── tier / disposition / gate ────────────────────────────────────────────────────


def test_warn_violation_is_warning_disposition_and_keeps_gate_green(
    tmp_path: Path,
) -> None:
    (tmp_path / "m.py").write_text('import os\nk = os.getenv("ATLAN_API_KEY")\n')
    sarif_file = tmp_path / "out.sarif"
    code = main(
        [
            "--root",
            str(tmp_path),
            str(tmp_path / "m.py"),
            "--sarif-output",
            str(sarif_file),
        ]
    )
    # WARN tier: visible/counted but non-blocking.
    assert code == 0
    report = SarifReport.model_validate(msgspec.json.decode(sarif_file.read_text()))
    dispositions = [derive_disposition(r) for r in report.runs[0].results]
    assert dispositions == [Disposition.WARNING]


# ── S002: standalone utility scripts at the repo root ──────────────────────────────
# A root-level script with its own __main__ block never ships (images copy app/ and
# main.py) and reads its credentials from a local .env, like a dev harness. Flagging
# it sent the remediation lane to wrap two such scripts in a SecretStore and add
# tests for them, which only added code nothing in production runs.

_UTILITY = (
    "import os\n"
    "def fetch():\n"
    "    return os.getenv('NETSUITE_CONSUMER_SECRET')\n"
    "if __name__ == '__main__':\n"
    "    fetch()\n"
)


def _s002(src: str, file: str) -> list[str]:
    return [f.rule_id for f in scan_text(src, file) if f.rule_id == "S002"]


def test_s002_skips_a_standalone_utility_script_at_the_repo_root() -> None:
    assert _s002(_UTILITY, "hailmary.py") == []


def test_s002_still_flags_the_same_read_in_shipped_or_imported_code() -> None:
    assert _s002(_UTILITY, "app/hailmary.py") == ["S002"]  # inside the shipped package
    assert _s002(_UTILITY, "main.py") == ["S002"]  # the container entry point
    no_guard = _UTILITY.split("if __name__")[0]
    assert _s002(no_guard, "helpers.py") == ["S002"]  # a root module other code imports


def test_s002_a_non_equality_name_test_is_not_a_main_guard() -> None:
    # `if __name__ != "__main__":` runs when the module is imported, so the read ships.
    src = "import os\nif __name__ != '__main__':\n    token = os.getenv('API_TOKEN')\n"
    assert _s002(src, "worker.py") == ["S002"]


def test_s001_still_flags_a_hardcoded_secret_in_a_standalone_utility() -> None:
    src = _UTILITY + "password = 'hunter2-real-value'\n"
    assert [f.rule_id for f in scan_text(src, "seed_fixtures.py")] == ["S001"]


def test_secret_hygiene_rules_are_never_applied_unattended() -> None:
    # Their fixes change where a credential comes from at runtime, or what an auth
    # value holds; no gate proves the replacement resolves the same secret, so the
    # remediation lane must route them to a person (security.prose.md, suggest-only).
    for rule_id in ("S001", "S002"):
        rule = get_rule(rule_id)
        assert rule.autofixable is False, rule_id
        assert rule.remediation_reference is not None
        assert rule.remediation_reference.kind.value == "guide"


# ── S003 CredentialInTaskPayload ─────────────────────────────────────────────────

_S003_HEADER = (
    "from typing import Annotated, ClassVar, Literal\n"
    "import typing\n"
    "from pydantic import Field, SecretStr\n"
    "from application_sdk.app import App, task\n"
    "from application_sdk.contracts import Input, Output\n"
    "from application_sdk.credentials import (\n"
    "    CredentialMap, CredentialRef, CredentialValue, InlineCredentials,\n"
    ")\n"
)
_S003_HEADER_LINES = _S003_HEADER.count("\n")


def _s003_findings(body: str, file: str = "app/connector.py") -> list[Finding]:
    """S003 findings for *body* placed under the SDK imports."""
    return [f for f in scan_text(_S003_HEADER + body, file) if f.rule_id == "S003"]


def _s003(body: str) -> list[str]:
    return [f.message for f in _s003_findings(body)]


def _flagged_fields(body: str) -> list[str]:
    """``Class.field`` for each field finding, in source order."""
    return [m.split("'")[1] for m in _s003(body)]


def _task(*lines: str) -> str:
    """A task that resolves ``creds`` and then runs *lines*."""
    body = "".join(f"        {line}\n" for line in lines)
    return (
        "class DemoApp(App):\n"
        "    @task(timeout_seconds=60)\n"
        "    async def setup(self, input):\n"
        "        creds = await self.context.resolve_credential_raw(input.credential_ref)\n"
        f"{body}"
    )


def test_s003_fires_on_credential_named_contract_fields() -> None:
    """The shape found in production: a setup task's output hands the secret on."""
    findings = _s003_findings(
        "class ConnectionOutput(Output):\n"
        '    username: str = ""\n'
        '    secret: str = ""\n'
        '    atlan_api_key: str = ""\n'
        "class SyncInput(Input):\n"
        "    client_secret: str | None = None\n"
        '    password: "str" = ""\n'
        "    source_credentials: dict = {}\n"
    )
    assert [f.message.split("'")[1] for f in findings] == [
        "ConnectionOutput.secret",
        "ConnectionOutput.atlan_api_key",
        "SyncInput.client_secret",
        "SyncInput.password",
        "SyncInput.source_credentials",
    ]
    # Anchored on the field, not the class, so a directive can sit on the field.
    assert [f.line - _S003_HEADER_LINES for f in findings] == [3, 4, 6, 7, 8]


def test_s003_silent_on_reference_types() -> None:
    assert not _s003(
        "class FetchInput(Input):\n"
        '    credential_guid: str = ""\n'
        "    credential_ref: CredentialRef | None = None\n"
        "    metabase_credential: CredentialRef | None = None\n"
        '    quoted_credential: "CredentialRef | None" = None\n'
        "    agent_credential: AgentCredentialSpec | None = None\n"
    )


def test_s003_fires_on_inline_map_types_outside_the_inline_channel() -> None:
    """``CredentialMap`` / ``InlineCredentials`` hold plaintext scalars
    (``CredentialValue = str | int | float | bool | None``), so the type does not
    make a credential-named field safe; only the inline-channel field names do."""
    assert _flagged_fields(
        "class FetchInput(Input):\n"
        "    source_credentials: CredentialMap = {}\n"
        "    other_credentials: InlineCredentials = []\n"
        "    password: CredentialValue = None\n"
        "class SetupOutput(Output):\n"
        "    credentials: CredentialMap = {}\n"
    ) == [
        "FetchInput.source_credentials",
        "FetchInput.other_credentials",
        "FetchInput.password",
        "SetupOutput.credentials",
    ]


def test_s003_a_reference_type_does_not_excuse_a_string_in_the_same_union() -> None:
    assert _flagged_fields(
        "class FetchInput(Input):\n    password: str | CredentialRef = ''\n"
    ) == ["FetchInput.password"]


def test_s003_silent_on_a_masked_secret_type() -> None:
    """pydantic's SecretStr serializes as a mask, so the value is not stored."""
    assert not _s003(
        "class FetchInput(Input):\n"
        "    password: SecretStr | None = None\n"
        "    private_key: SecretBytes | None = None\n"
        "    client_secret: list[SecretStr] = []\n"
    )


def test_s003_inline_channel_is_exempt_on_an_input_only() -> None:
    """Production leaves the inline channel empty on inputs: ``/workflows/v1/start``
    strips ``credentials`` and a task's ``inline_credentials`` is filled from it.
    A task result is different — that is where a resolved credential gets out.

    Apps below SDK 3.40 type the inline channel with their own aliases, so a type
    check alone would flag a field production never fills.
    """
    assert not _s003(
        "class RunInput(Input):\n"
        "    credentials: list[dict[str, str]] | dict[str, str] = {}\n"
        "class FetchInput(Input):\n"
        "    inline_credentials: dict[str, str] = {}\n"
    )
    assert _flagged_fields(
        "class SetupOutput(Output):\n"
        "    credentials: dict[str, str] = {}\n"
        "    inline_credentials: dict[str, str] = {}\n"
    ) == ["SetupOutput.credentials", "SetupOutput.inline_credentials"]


def test_s003_entrypoint_input_keeps_only_the_field_start_strips() -> None:
    """``/workflows/v1/start`` deletes ``credentials`` from the entry-point body and
    validates the rest, so an entry-point ``inline_credentials`` goes into history
    as the caller sent it.  A task input keeps the exemption: it is filled from the
    stripped field, so a deployed run leaves it empty."""
    assert _flagged_fields(
        "from application_sdk.app import entrypoint\n"
        "class RunInput(Input):\n"
        "    credentials: InlineCredentials = []\n"
        "    inline_credentials: CredentialMap = {}\n"
        "class FetchInput(Input):\n"
        "    inline_credentials: CredentialMap = {}\n"
        "class DemoApp(App):\n"
        "    @entrypoint\n"
        "    async def run(self, input: RunInput) -> Output:\n"
        "        ...\n"
    ) == ["RunInput.inline_credentials"]


def test_s003_silent_on_fields_that_cannot_hold_a_secret() -> None:
    assert not _s003(
        "class FetchInput(Input):\n"
        "    has_password: bool = False\n"
        "    has_secret: typing.Optional[bool] = None\n"
        "    refresh_token: Annotated[int, Field(ge=0)] = 0\n"
        "    has_api_key: Annotated[bool, Field(description='set when a key exists')] = False\n"
        "    auth_credential: Literal['basic', 'oauth'] = 'basic'\n"
        "    _token: str = ''\n"
        "    token_url: str = ''\n"
        "    password: ClassVar[str] = 'x-not-a-field'\n"
        "    private_key: Path | None = None\n"
        "    source_credentials: dict[str, CredentialRef] = {}\n"
    )


def test_s003_reads_the_type_inside_annotated_and_dotted_names() -> None:
    assert _flagged_fields(
        "class FetchInput(Input):\n"
        "    password: Annotated[str, Field(min_length=1)] = ''\n"
        "    client_secret: typing.Optional[str] = None\n"
    ) == ["FetchInput.password", "FetchInput.client_secret"]


def test_s003_token_fields_fire_only_for_auth_tokens() -> None:
    """A cursor or a resource id a source API calls a token is not a credential.

    ``workspace_token`` is the false positive a fleet run surfaced: Mode's
    workspace id, written into the app's own output records.
    """
    assert _flagged_fields(
        "class FetchInput(Input):\n"
        '    next_page_token: str = ""\n'
        "    continuation_token: str | None = None\n"
        '    pagination_token: str = ""\n'
        '    workspace_token: str = ""\n'
        '    token: str = ""\n'
        '    access_token: str = ""\n'
        '    atlan_api_token: str = ""\n'
        '    refresh_token: str = ""\n'
        '    session_token: str = ""\n'
    ) == [
        "FetchInput.token",
        "FetchInput.access_token",
        "FetchInput.atlan_api_token",
        "FetchInput.refresh_token",
        "FetchInput.session_token",
    ]


def test_s003_silent_on_a_class_that_is_not_an_sdk_contract() -> None:
    assert not _s003('class ApiClientConfig:\n    password: str = ""\n')
    foreign = (
        "from pydantic_ai import Output\n"
        'class AgentReply(Output):\n    password: str = ""\n'
    )
    assert not [f for f in scan_text(foreign, "x.py") if f.rule_id == "S003"]


def test_s003_fires_when_a_task_returns_the_whole_credential() -> None:
    for body in (
        "return creds",
        "return SetupOutput(auth=creds)",
        "return SetupOutput(**creds)",
        "return SetupOutput(auth=creds or {})",
        "return SetupOutput(config=dict(creds))",
        "return SetupOutput(config=creds.copy())",
        "return SetupOutput(config=creds.model_dump())",
        "return SetupOutput(pairs=creds.items())",
        "return SetupOutput(config=creds.to_dict())",
        "return SetupOutput(headers=creds.to_headers())",
        "return SetupOutput(header=creds.to_auth_header())",
        "return SetupOutput(auth=creds) if input.ok else SetupOutput()",
        "return SetupOutput(wrapped=Wrapper(creds))",
        "return creds, 1",
        "return SetupOutput(blob=json.dumps(creds))",
        'return {"auth": creds}',
    ):
        messages = _s003(_task(body))
        assert len(messages) == 1, body
        assert "returns the whole credential" in messages[0], body


def test_s003_fires_when_a_task_returns_a_credential_named_key() -> None:
    """The output field's own name does not matter: ``key`` is not credential-named."""
    for body, what in (
        ('return SetupOutput(key=creds["api_key"])', "the 'api_key' value"),
        (
            'return SetupOutput(key=creds.get("client_secret", ""))',
            "the 'client_secret' value",
        ),
        ('return SetupOutput(key=creds.pop("password"))', "the 'password' value"),
        ("return SetupOutput(key=creds.password)", "the 'password' value"),
        (
            'return SetupOutput(key=creds["extra"]["client_secret"])',
            "the 'client_secret' value",
        ),
        ('return SetupOutput(extra=creds.get("extra", {}))', "the 'extra' section"),
        (
            "return SetupOutput(dsn=f\"pg://u:{creds['password']}@host\")",
            "the 'password' value",
        ),
    ):
        messages = _s003(_task(body))
        assert len(messages) == 1, body
        assert f"returns {what}" in messages[0], body


def test_s003_follows_a_resolution_call_returned_without_a_local() -> None:
    """The call written straight into the result is the same leak as a local."""

    def task(line: str) -> str:
        return (
            "class DemoApp(App):\n"
            "    @task(timeout_seconds=60)\n"
            "    async def setup(self, input):\n"
            f"        {line}\n"
        )

    ref = "input.credential_ref"
    for line, what in (
        (
            f"return SetupOutput(value=await self.context.resolve_credential_raw({ref}))",
            "the whole credential",
        ),
        (
            f"return await self.context.resolve_credential_raw({ref})",
            "the whole credential",
        ),
        (f"return SetupOutput(**self._get_creds({ref}))", "the whole credential"),
        (
            f'return SetupOutput(key=(await self.context.resolve_credential_raw({ref}))["password"])',
            "the 'password' value",
        ),
    ):
        messages = _s003(task(line))
        assert len(messages) == 1, line
        assert f"returns {what}" in messages[0], line
        assert (
            "resolve_credential_raw(...)" in messages[0]
            or "_get_creds(...)" in messages[0]
        )
    for line in (
        f"return await self._fetch(await self.context.resolve_credential_raw({ref}))",
        f'return SetupOutput(host=(await self.context.resolve_credential_raw({ref}))["host"])',
        f"return SetupOutput(ref=await self.context.resolve_credential_ref({ref}))",
    ):
        assert not _s003(task(line)), line


def test_s003_silent_when_a_task_only_uses_the_credential() -> None:
    """Resolve-then-delegate is the normal task shape and must stay silent."""
    for body in (
        "return SetupOutput(count=1)",
        "return await self._fetch_databases(creds, input)",
        "return SetupOutput(passed=await self.handler.test_auth(credentials=creds))",
        'return SetupOutput(host=creds["host"])',
        'return SetupOutput(host=creds["extra"]["host"])',
        'return SetupOutput(user=creds.get("username", ""))',
        "return SetupOutput(host=creds.host)",
        "return SetupOutput(field_count=len(creds))",
        "return SetupOutput(found=bool(creds))",
        "return SetupOutput(found=creds is not None)",
        'return SetupOutput(has_password="password" in creds)',
        'return SetupOutput(host=creds["host"] if creds else "")',
        "return SetupOutput(keys=[k for k in creds])",
        "return SetupOutput(keys=list(creds))",
        "return SetupOutput(ok=creds and True)",
        "return SetupOutput(key=creds[name])",
    ):
        assert not _s003(_task(body)), body


def test_s003_return_shape_needs_a_task_and_a_resolution_call() -> None:
    not_a_task = (
        "class DemoApp(App):\n"
        "    async def _build_client(self, input):\n"
        "        creds = await self.context.resolve_credential_raw(input.credential_ref)\n"
        "        return creds\n"
    )
    assert not _s003(not_a_task)
    not_resolved = (
        "class DemoApp(App):\n"
        "    @task(timeout_seconds=60)\n"
        "    async def setup(self, input):\n"
        "        creds = CredentialRef.resolve(input)\n"
        "        ref = self.resolve_credential_ref(input)\n"
        "        return SetupOutput(credential_ref=creds, other=ref)\n"
    )
    assert not _s003(not_resolved)


def test_s003_follows_sdk_resolvers_and_app_helpers_named_like_one() -> None:
    for call in (
        "await self.context.resolve_credential(ref)",
        "await self.context.resolve_credential_raw(ref)",
        "await self.context.resolve_credential_raw_or_inline(ref, inline)",
        "await resolver.resolve_raw(ref)",
        "await vault.get_credentials(guid)",
        'await self.context.get_secret("snowflake_password")',
        "await self.context.get_secret(name)",
        'await self.context.get_secret_optional("API_KEY")',
        "await self._resolve_credentials(input)",
        "resolve_credentials(input)",
        "self._get_source_creds()",
    ):
        src = (
            "class DemoApp(App):\n"
            "    @sdk_task(timeout_seconds=60)\n"
            "    async def setup(self, input):\n"
            f"        value: dict = {call}\n"
            "        return SetupOutput(value=value)\n"
        )
        src = "from application_sdk.app import task as sdk_task\n" + src
        assert len(_s003(src)) == 1, call


def test_s003_does_not_follow_calls_that_return_no_secret() -> None:
    """Config read from the secret store, a cleaned copy, a label, a path, a ref."""
    for call in (
        'await self.context.get_secret("BUCKET_NAME")',
        'await get_deployment_secret("tenant_name")',
        "await self.get_masked_credentials(ref)",
        "self.get_secret_name()",
        "self.load_credentials_schema()",
        "await resolve_credential_file(ref)",
    ):
        src = (
            "class DemoApp(App):\n"
            "    @task(timeout_seconds=60)\n"
            "    async def setup(self, input):\n"
            f"        value = {call}\n"
            "        return SetupOutput(value=value)\n"
        )
        assert not _s003(src), call


def test_s003_reads_returns_inside_blocks_without_crashing() -> None:
    src = _task(
        "try:",
        "    with open(input.path) as handle:",
        "        match input.mode:",
        '            case "a":',
        "                return SetupOutput(auth=creds)",
        "            case _:",
        "                return SetupOutput()",
        "except* ValueError:",
        "    return SetupOutput()",
    )
    assert len(_s003(src)) == 1


def test_s003_follows_a_walrus_binding() -> None:
    src = (
        "class DemoApp(App):\n"
        "    @task(timeout_seconds=60)\n"
        "    async def setup(self, input):\n"
        "        if (creds := await self.context.resolve_credential_raw(input.ref)):\n"
        "            return SetupOutput(auth=creds)\n"
        "        return SetupOutput()\n"
    )
    assert len(_s003(src)) == 1


def test_s003_drops_a_name_that_is_also_bound_to_something_else() -> None:
    """Without flow analysis a reused name cannot be trusted either way."""
    assert not _s003(
        _task(
            "creds = await self.client.list_databases()",
            "return SetupOutput(dbs=creds)",
        )
    )


def test_s003_ignores_a_return_inside_a_nested_function() -> None:
    assert not _s003(
        _task(
            "def build():",
            "    return creds",
            "client = Client(build)",
            "return SetupOutput(count=client.count())",
        )
    )


def test_s003_reports_one_finding_per_return() -> None:
    body = 'return SetupOutput(a=creds["password"], b=creds["api_key"], c=creds)'
    assert len(_s003(_task(body))) == 1


def test_s003_return_finding_is_anchored_on_the_return_and_suppressible() -> None:
    src = _task(
        "# conformance: ignore[S003] returns a public share id the API calls api_key",
        'return SetupOutput(share=creds["api_key"])',
    )
    (finding,) = _s003_findings(src)
    assert finding.line - _S003_HEADER_LINES == 6
    assert finding.suppressed is True


def test_s003_field_finding_suppressed_by_directive_line_above() -> None:
    (finding,) = _s003_findings(
        "class FetchInput(Input):\n"
        "    # conformance: ignore[S003] share-link id the source API calls a secret\n"
        '    share_secret: str = ""\n'
    )
    assert finding.suppressed is True
    assert finding.suppression_justification == (
        "share-link id the source API calls a secret"
    )


def test_s003_still_scans_a_standalone_utility_script() -> None:
    """S002 skips a repo-root script with a ``__main__`` block; S003 does not."""
    src = (
        "from application_sdk.contracts import Output\n"
        'class Out(Output):\n    password: str = ""\n'
        'if __name__ == "__main__":\n    pass\n'
    )
    assert [f.rule_id for f in scan_text(src, "tool.py")] == ["S003"]


def test_s003_message_never_echoes_a_value() -> None:
    """The finding names the field, the task and the key — never what they hold."""
    src = 'class Out(Output):\n    password: str = "hunter2"\n'
    messages = _s003(src)
    assert messages and all("hunter2" not in m for m in messages)


def test_s003_is_warn_tier_and_both_scoped() -> None:
    rule = get_rule("S003")
    assert rule.tier == EnforcementTier.WARN
    assert rule.scope == RuleScope.BOTH
    assert rule.autofixable is False
