"""Tests for :mod:`application_sdk.credentials.agent` and
:class:`application_sdk.credentials.spec.AgentCredentialSpec`.

Covers the agent-shape credential resolution path: substitution of
ref-keys against an external secret bundle, dotted-key expansion into
nested dicts, v2-compatible behaviour for nested ``extra`` payloads,
the :class:`AgentCredentialSpec` typed model, and the error contract
for malformed input. Single-key store lookups live in
``test_agent_store_access.py`` and CredentialRef / CredentialResolver
routing in ``test_agent_resolver.py``.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from application_sdk import constants
from application_sdk.common.transforms import expand_dotted_keys
from application_sdk.credentials.agent import (
    _bundle_store_error,
    _substitute,
    resolve_agent_json,
)
from application_sdk.credentials.errors import (
    CredentialNotFoundError,
    CredentialParseError,
    CredentialValidationError,
)
from application_sdk.credentials.spec import AgentCredentialSpec
from application_sdk.errors.categories import Audience
from application_sdk.infrastructure import context as infra_context
from application_sdk.infrastructure.secrets import (
    SdrSecretStoreAccessDeniedError,
    SecretNotFoundError,
    SecretStoreAccessDeniedError,
    SecretStoreError,
    SecretStoreUnavailableError,
    SecretStoreUnreachableError,
)
from tests.unit.credentials._agent_support import (  # noqa: F401
    CLOUDSQL_POSTGRES_AGENT_JSON,
    _bundle,
    _no_bundle_fetch_retry,
    _store_with,
)

# ---------------------------------------------------------------------------
# AgentCredentialSpec — typed model tests
# ---------------------------------------------------------------------------


class TestAgentCredentialSpec:
    def test_parse_from_json_string(self) -> None:
        spec = AgentCredentialSpec.model_validate(CLOUDSQL_POSTGRES_AGENT_JSON)
        assert spec.agent_name == "cloudsql-postgres-agent"
        assert spec.secret_manager == "awssecretmanager"
        assert spec.secret_path == "atlan/dev/cloudsql"
        assert spec.auth_type == "basic"
        assert spec.host == "34.122.182.89"
        assert spec.port == 5432
        assert spec.aws_region == "ap-south-1"
        assert spec.connect_by == "host"

    def test_parse_from_dict(self) -> None:
        d = json.loads(CLOUDSQL_POSTGRES_AGENT_JSON)
        spec = AgentCredentialSpec.model_validate(d)
        assert spec.agent_name == "cloudsql-postgres-agent"
        assert spec.secret_path == "atlan/dev/cloudsql"

    def test_parse_from_spec_instance(self) -> None:
        spec = AgentCredentialSpec.model_validate(CLOUDSQL_POSTGRES_AGENT_JSON)
        spec2 = AgentCredentialSpec.model_validate(spec)
        assert spec2.agent_name == spec.agent_name

    def test_dotted_keys_in_model_extra(self) -> None:
        spec = AgentCredentialSpec.model_validate(CLOUDSQL_POSTGRES_AGENT_JSON)
        assert spec.model_extra is not None
        assert "basic.username" in spec.model_extra
        assert "basic.password" in spec.model_extra
        assert "extra.database" in spec.model_extra

    def test_to_raw_dict_round_trips(self) -> None:
        spec = AgentCredentialSpec.model_validate(CLOUDSQL_POSTGRES_AGENT_JSON)
        raw = spec.to_raw_dict()
        # Typed fields use alias names
        assert raw["agent-name"] == "cloudsql-postgres-agent"
        assert raw["secret-path"] == "atlan/dev/cloudsql"
        assert raw["auth-type"] == "basic"
        # Dotted keys preserved
        assert raw["basic.username"] == "username"
        assert raw["extra.database"] == "database"

    def test_is_populated(self) -> None:
        spec = AgentCredentialSpec.model_validate(CLOUDSQL_POSTGRES_AGENT_JSON)
        assert spec.is_populated()

    def test_empty_string_not_populated(self) -> None:
        spec = AgentCredentialSpec.model_validate("")
        assert not spec.is_populated()

    def test_empty_dict_not_populated(self) -> None:
        spec = AgentCredentialSpec.model_validate({})
        assert not spec.is_populated()

    def test_ae_placeholder_agent_name_not_populated(self) -> None:
        spec = AgentCredentialSpec.model_validate(
            {
                "agent-name": "agent-name",
                "secret-manager": "",
                "secret-path": "",
                "auth-type": "",
                "host": "",
                "port": 0,
            }
        )
        assert not spec.is_populated()

    def test_agent_name_without_secret_ref_not_populated(self) -> None:
        spec = AgentCredentialSpec.model_validate({"agent-name": "acme-prod-agent"})
        assert not spec.is_populated()

    def test_agent_spec_with_secret_ref_is_populated(self) -> None:
        spec = AgentCredentialSpec.model_validate(
            {"agent-name": "acme-prod-agent", "secret-path": "atlan/prod/acme"}
        )
        assert spec.is_populated()

    def test_single_key_spec_without_secret_path_is_populated(self) -> None:
        # single-key fetches per ref-key, so no secret_path is needed.
        spec = AgentCredentialSpec.model_validate(
            {
                "agent-name": "acme-prod-agent",
                "key-type": "single-key",
                "basic.username": "SDR_MYSQL_USERNAME",
            }
        )
        assert spec.is_populated()

    def test_secret_manager_only_not_populated(self) -> None:
        # secret_manager is not a fetch anchor.
        spec = AgentCredentialSpec.model_validate(
            {"agent-name": "acme-prod-agent", "secret-manager": "awssecretmanager"}
        )
        assert not spec.is_populated()

    def test_multi_key_spec_without_secret_path_not_populated(self) -> None:
        # Only single-key is a fetch anchor on its own; multi-key still
        # needs secret_path to fetch the bundle from.
        spec = AgentCredentialSpec.model_validate(
            {"agent-name": "acme-prod-agent", "key-type": "multi-key"}
        )
        assert not spec.is_populated()

    def test_invalid_json_raises_parse_error(self) -> None:
        import pytest

        with pytest.raises(CredentialParseError, match="not valid JSON"):
            AgentCredentialSpec.model_validate("{not-json")

    def test_non_dict_json_raises_parse_error(self) -> None:
        import pytest

        with pytest.raises(CredentialParseError, match="must be a JSON object"):
            AgentCredentialSpec.model_validate(json.dumps(["a", "b"]))

    def test_secret_path_strips_whitespace_from_dict(self) -> None:
        spec = AgentCredentialSpec.model_validate({"secret-path": "  atlan/dev/foo  "})
        assert spec.secret_path == "atlan/dev/foo"

    def test_secret_path_whitespace_only_normalizes_to_empty(self) -> None:
        spec = AgentCredentialSpec.model_validate({"secret-path": "   "})
        assert spec.secret_path == ""

    def test_secret_path_strips_whitespace_from_json_string(self) -> None:
        spec = AgentCredentialSpec.model_validate('{"secret-path": " padded "}')
        assert spec.secret_path == "padded"


# ---------------------------------------------------------------------------
# resolve_agent_json — happy path
# ---------------------------------------------------------------------------


class TestResolveAgentJsonHappyPath:
    async def test_resolves_cloudsql_postgres_payload_to_nested_extra(self) -> None:
        """The exact dbbi-331 payload resolves to a dict that drops
        straight into the v3 SQL client's ``load(credentials)``.
        """
        store = _store_with(
            **{
                "atlan/dev/cloudsql": _bundle(
                    username="real_pg_user",
                    password="real_pg_password",
                    database="real_pg_db",
                )
            }
        )

        resolved = await resolve_agent_json(CLOUDSQL_POSTGRES_AGENT_JSON, store)

        # Literal fields are preserved as-is.
        assert resolved["host"] == "34.122.182.89"
        assert resolved["port"] == 5432
        assert resolved["authType"] == "basic"
        assert resolved["aws-region"] == "ap-south-1"

        # Auth-prefixed fields promoted to root level.
        assert resolved["username"] == "real_pg_user"
        assert resolved["password"] == "real_pg_password"
        assert "basic" not in resolved

        assert resolved["extra"] == {
            "database": "real_pg_db",
            # compiled_url was a literal value (not in bundle), copied through.
            "compiled_url": "postgresql+asyncpg://34.122.182.89:5432/database",
        }

        # credentialSource added
        assert resolved["credentialSource"] == "agent"

        # No dotted keys remain after expansion.
        assert not any("." in k for k in resolved)

    async def test_flatten_auth_section_deep_merges_extra(self) -> None:
        """Root-level ``extra.*`` and auth-section ``extra`` must
        deep-merge into a single ``extra`` dict (GCP-WIF pattern).
        """
        agent_json = json.dumps(
            {
                "agent-name": "bq-agent",
                "secret-path": "p",
                "auth-type": "gcp-wif",
                "extra.connect_type": "public",
                "gcp-wif.extra.project_id": "my-project",
                "gcp-wif.extra.service_account_email": "sa@gcp.iam",
            }
        )
        store = _store_with(p=_bundle())
        r = await resolve_agent_json(agent_json, store)

        assert isinstance(r["extra"], dict)
        assert r["extra"]["connect_type"] == "public"
        assert r["extra"]["project_id"] == "my-project"
        assert r["extra"]["service_account_email"] == "sa@gcp.iam"

    async def test_literal_keys_never_substituted_even_if_they_match_bundle(
        self,
    ) -> None:
        """``host``/``port``/``aws-region`` are literals. If a bundle
        happens to carry a key of the same string, the literal wins.
        """
        agent_json = json.dumps(
            {
                "agent-name": "test-agent",
                "auth-type": "basic",
                "secret-path": "bundle",
                "host": "literal.example.com",
                "port": 5432,
                "aws-region": "ap-south-1",
                "basic.username": "username",
            }
        )
        # Bundle contains a key `literal.example.com` — but ``host`` is
        # in _LITERAL_KEYS so it should never be treated as a ref.
        store = _store_with(
            bundle=_bundle(
                **{
                    "literal.example.com": "SHOULD_NOT_WIN",
                    "ap-south-1": "SHOULD_NOT_WIN",
                    "username": "real_user",
                }
            )
        )

        resolved = await resolve_agent_json(agent_json, store)

        assert resolved["host"] == "literal.example.com"
        assert resolved["aws-region"] == "ap-south-1"
        assert resolved["username"] == "real_user"

    async def test_missing_ref_key_stays_as_ref(self) -> None:
        """v2 parity for non-secret fields: if the bundle doesn't have a
        ref-key, leave the placeholder in place rather than raising.
        Downstream connect will surface a meaningful error.
        """
        agent_json = json.dumps(
            {
                "agent-name": "test-agent",
                "auth-type": "basic",
                "secret-path": "bundle",
                "host": "h",
                "basic.username": "username",  # MISSING from bundle
                "basic.password": "password",  # present in bundle
            }
        )
        store = _store_with(bundle=_bundle(password="real_pass"))

        resolved = await resolve_agent_json(agent_json, store)

        assert resolved["password"] == "real_pass"
        # Ref-key preserved verbatim when no bundle entry matches.
        assert resolved["username"] == "username"

    async def test_missing_ref_key_for_a_sensitive_field_is_refused(self) -> None:
        """A password the bundle has no entry for is not sent as typed: the
        value is a secret typed into the config, not a reference."""
        agent_json = json.dumps(
            {
                "agent-name": "test-agent",
                "auth-type": "basic",
                "secret-path": "bundle",
                "host": "h",
                "basic.username": "username",  # present in bundle
                "basic.password": "a-real-password",  # MISSING from bundle
            }
        )
        store = _store_with(bundle=_bundle(username="real_user"))

        with pytest.raises(CredentialValidationError) as exc_info:
            await resolve_agent_json(agent_json, store)

        assert "basic.password" in str(exc_info.value)
        assert "a-real-password" not in str(exc_info.value)

    async def test_unused_auth_tab_literal_does_not_fail(self) -> None:
        """A left-over field from an auth tab the user did not pick is never
        sent, so its literal value does not fail the run."""
        agent_json = json.dumps(
            {
                "agent-name": "test-agent",
                "auth-type": "basic",
                "secret-path": "bundle",
                "host": "h",
                "basic.username": "username",
                "basic.password": "password",
                "iam_user.password": "left-over-literal",  # not the selected tab
            }
        )
        store = _store_with(bundle=_bundle(username="real_user", password="pw"))

        resolved = await resolve_agent_json(agent_json, store)

        assert resolved["username"] == "real_user"

    async def test_v2_style_nested_extra_also_resolved(self) -> None:
        """Backward compat: if the upstream emits v2-style nested
        ``extra: {k: ref}``, those refs are also substituted.
        """
        agent_json = json.dumps(
            {
                "agent-name": "test-agent",
                "secret-path": "bundle",
                "host": "h",
                "auth-type": "basic",
                "username": "user_ref",
                "password": "pass_ref",
                "extra": {
                    "database": "db_ref",
                    "compiled_url": "postgresql+asyncpg://...",
                },
            }
        )
        store = _store_with(
            bundle=_bundle(user_ref="real_user", pass_ref="real_pw", db_ref="real_db")
        )

        resolved = await resolve_agent_json(agent_json, store)

        assert resolved["username"] == "real_user"
        assert resolved["password"] == "real_pw"
        assert resolved["extra"]["database"] == "real_db"
        # Literal inside nested extra is preserved.
        assert resolved["extra"]["compiled_url"] == "postgresql+asyncpg://..."

    async def test_bundle_returned_as_dict_directly(self) -> None:
        """Some SecretStore backends may return a pre-parsed dict rather
        than a JSON string. Accept both.
        """

        class DictReturningStore:
            async def get(self, name: str) -> Any:
                return {"user_ref": "real_user"}

        agent_json = json.dumps(
            {
                "agent-name": "test-agent",
                "auth-type": "basic",
                "secret-path": "bundle",
                "basic.username": "user_ref",
            }
        )
        resolved = await resolve_agent_json(agent_json, DictReturningStore())  # type: ignore[arg-type]
        assert resolved["username"] == "real_user"


# ---------------------------------------------------------------------------
# resolve_agent_json — error paths
# ---------------------------------------------------------------------------


class TestResolveAgentJsonErrorPaths:
    async def test_invalid_agent_json_raises_parse_error(self) -> None:
        import pytest

        store = _store_with()
        with pytest.raises(CredentialParseError, match="not valid JSON"):
            await resolve_agent_json("{not-json", store)

    async def test_agent_json_not_a_dict_raises_parse_error(self) -> None:
        import pytest

        store = _store_with()
        with pytest.raises(CredentialParseError, match="must be a JSON object"):
            await resolve_agent_json(json.dumps(["a", "b"]), store)

    async def test_missing_secret_path_skips_bundle_fetch(self) -> None:
        store = _store_with()
        agent_json = json.dumps(
            {"agent-name": "test", "host": "h", "basic.username": "u"}
        )
        result = await resolve_agent_json(agent_json, store)
        assert result["host"] == "h"

    async def test_empty_secret_path_skips_bundle_fetch(self) -> None:
        store = _store_with()
        agent_json = json.dumps(
            {
                "agent-name": "test",
                "auth-type": "basic",
                "secret-path": "",
                "basic.username": "u",
            }
        )
        result = await resolve_agent_json(agent_json, store)
        assert result["username"] == "u"

    async def test_secret_not_found_raises_credential_not_found(self) -> None:
        import pytest

        store = _store_with()  # empty — no bundle at the path
        agent_json = json.dumps(
            {"agent-name": "test", "secret-path": "missing/path", "basic.username": "u"}
        )
        with pytest.raises(CredentialNotFoundError):
            await resolve_agent_json(agent_json, store)

    async def test_generic_store_failure_raised_as_store_error_not_auth(
        self,
    ) -> None:
        """A SecretStore backend that raises a plain SecretStoreError directly
        (not via classify_secret_fetch_error's not-found/cold-start typing)
        is a genuine, undifferentiated failure and must escalate — this
        module stays backend-opaque and never re-interprets SecretStoreError
        itself; only SecretNotFoundError means "absent".

        It escalates as a ``SecretStoreError`` (DEPENDENCY_UNAVAILABLE), not a
        ``CredentialError``: the latter is an ``AuthError``, which counted every
        failing vault as an AUTH failure blamed on the user (FND-4077). Dapr's own
        genuinely-missing-key case is classified as SecretNotFoundError at
        the source (see test_classify_secret_fetch_error_missing_key_is_not_found
        in tests/unit/infrastructure/test_dapr_wrappers.py), not here.
        """
        import pytest

        class FlakyStore:
            async def get(self, name: str) -> str:
                raise SecretStoreError("upstream dapr outage")

        agent_json = json.dumps(
            {"agent-name": "test", "secret-path": "p", "basic.username": "u"}
        )
        # The clean, customer-facing message is raised; the raw backend detail
        # ("dapr outage") is logged (scrubbed), not embedded in the message.
        with pytest.raises(SecretStoreError, match="Secret store failed") as exc_info:
            await resolve_agent_json(agent_json, FlakyStore())  # type: ignore[arg-type]

        from application_sdk.errors import AuthError, FailureCategory

        assert not isinstance(exc_info.value, AuthError)
        assert exc_info.value.category is FailureCategory.DEPENDENCY_UNAVAILABLE
        assert "dapr outage" not in str(exc_info.value)
        assert exc_info.value.cause is None
        assert exc_info.value.__cause__ is None

    async def test_throttled_bundle_fetch_stays_retryable(self) -> None:
        """The retry hint survives the clean re-raise, so Temporal retries a
        throttled vault instead of failing the run."""

        class ThrottledStore:
            async def get(self, name: str) -> str:
                raise SecretStoreError(
                    "ThrottlingException: Rate exceeded",
                    secret_name=name,
                    retryable=True,
                )

        class RejectingStore:
            async def get(self, name: str) -> str:
                raise SecretStoreError("bad binding", secret_name=name, retryable=False)

        agent_json = json.dumps(
            {"agent-name": "test", "secret-path": "p", "basic.username": "u"}
        )
        with pytest.raises(SecretStoreError) as throttled:
            await resolve_agent_json(agent_json, ThrottledStore())  # type: ignore[arg-type]
        assert throttled.value.effective_retryable is True

        with pytest.raises(SecretStoreError) as rejected:
            await resolve_agent_json(agent_json, RejectingStore())  # type: ignore[arg-type]
        assert rejected.value.effective_retryable is False

    async def test_bundle_not_valid_json_raises_parse_error(self) -> None:
        import pytest

        store = _store_with(bundle="not-json-at-all")
        agent_json = json.dumps(
            {"agent-name": "test", "secret-path": "bundle", "basic.username": "u"}
        )
        with pytest.raises(CredentialParseError, match="not valid JSON"):
            await resolve_agent_json(agent_json, store)

    async def test_bundle_not_a_dict_raises_parse_error(self) -> None:
        import pytest

        store = _store_with(bundle=json.dumps(["a", "b"]))
        agent_json = json.dumps(
            {"agent-name": "test", "secret-path": "bundle", "basic.username": "u"}
        )
        with pytest.raises(CredentialParseError, match="must be a JSON object"):
            await resolve_agent_json(agent_json, store)


# ---------------------------------------------------------------------------
# resolve_agent_credential — single-key (per-field secret lookup) mode
# ---------------------------------------------------------------------------


class TestBundleFetchReadinessRetry:
    """The agent bundle fetch rides out a cold Dapr sidecar (transient fetch
    failures) but never retries a genuine missing secret."""

    _AGENT_JSON = json.dumps(
        {
            "agent-name": "t",
            "auth-type": "basic",
            "secret-path": "p",
            "basic.username": "u",
        }
    )

    async def test_retries_transient_failure_then_succeeds(
        self, fast_dapr_cold_start_retry
    ) -> None:
        calls = {"n": 0}

        class ColdThenReady:
            async def get(self, name: str) -> str:
                calls["n"] += 1
                if calls["n"] < 3:  # sidecar still cold on the first two tries
                    raise SecretStoreUnavailableError("p")
                return _bundle(user="real")

        result = await resolve_agent_json(self._AGENT_JSON, ColdThenReady())  # type: ignore[arg-type]
        assert calls["n"] == 3  # rode out the two cold failures
        assert result["agent-name"] == "t"

    async def test_missing_secret_is_not_retried(self, monkeypatch) -> None:
        # A generous window would let a retry loop run — but a genuine missing
        # secret must fail fast, on the first attempt.
        monkeypatch.setattr(
            "application_sdk.infrastructure._dapr.http.DAPR_COLD_START_MAX_WAIT_SECONDS",
            30.0,
        )
        calls = {"n": 0}

        class AlwaysMissing:
            async def get(self, name: str) -> str:
                calls["n"] += 1
                raise SecretNotFoundError("p")

        with pytest.raises(CredentialNotFoundError):
            await resolve_agent_json(self._AGENT_JSON, AlwaysMissing())  # type: ignore[arg-type]
        assert calls["n"] == 1  # not retried

    async def test_persistent_transient_failure_gives_up(
        self, deterministic_dapr_cold_start_deadline
    ) -> None:
        calls = {"n": 0}

        class AlwaysDown:
            async def get(self, name: str) -> str:
                calls["n"] += 1
                raise SecretStoreUnavailableError("p")

        with pytest.raises(SecretStoreUnreachableError) as exc_info:
            await resolve_agent_json(self._AGENT_JSON, AlwaysDown())  # type: ignore[arg-type]
        assert calls["n"] == 2  # retried once, then gave up at the deadline
        assert exc_info.value.attempts == 2

    async def test_non_transient_error_fails_fast(self, monkeypatch) -> None:
        # A genuine, non-connection store error (bad auth / binding / path) must
        # NOT be retried — it fails on the first attempt even with a generous
        # window, so a real misconfiguration doesn't block for the whole budget.
        monkeypatch.setattr(
            "application_sdk.infrastructure._dapr.http.DAPR_COLD_START_MAX_WAIT_SECONDS",
            30.0,
        )
        calls = {"n": 0}

        class BadBinding:
            async def get(self, name: str) -> str:
                calls["n"] += 1
                raise SecretStoreError("Failed to get secret: access denied")

        with pytest.raises(SecretStoreError) as exc_info:
            await resolve_agent_json(self._AGENT_JSON, BadBinding())  # type: ignore[arg-type]
        assert not isinstance(exc_info.value, SecretStoreUnavailableError)
        assert calls["n"] == 1  # not retried — not a transient/connection error

    async def test_genuine_store_error_fails_fast_regardless_of_message(
        self, monkeypatch
    ) -> None:
        # Classification is by TYPE now, not text: a plain SecretStoreError is
        # never retried even if its message looks connection-y — only
        # SecretStoreUnavailableError (raised by the infra layer for a real
        # transport failure) is transient.
        monkeypatch.setattr(
            "application_sdk.infrastructure._dapr.http.DAPR_COLD_START_MAX_WAIT_SECONDS",
            30.0,
        )
        calls = {"n": 0}

        class ConnectionyMessage:
            async def get(self, name: str) -> str:
                calls["n"] += 1
                raise SecretStoreError("All connection attempts failed")

        with pytest.raises(SecretStoreError) as exc_info:
            await resolve_agent_json(self._AGENT_JSON, ConnectionyMessage())  # type: ignore[arg-type]
        assert not isinstance(exc_info.value, SecretStoreUnavailableError)
        assert (
            calls["n"] == 1
        )  # not retried — type is SecretStoreError, not Unavailable

    async def test_cold_start_wait_not_rearmed_after_first_success(
        self, monkeypatch
    ) -> None:
        # Chris finding #2: once the store has answered this process, the long
        # cold-start wait is NOT re-armed — a later outage fails fast (single
        # attempt) rather than being masked for the whole 120s budget.
        monkeypatch.setattr(
            "application_sdk.infrastructure._dapr.http.DAPR_COLD_START_MAX_WAIT_SECONDS",
            30.0,
        )
        monkeypatch.setattr(
            "application_sdk.infrastructure._dapr.http.DAPR_WARM_RETRY_DELAYS_SECONDS",
            (0.0, 0.0),
        )
        calls = {"n": 0}

        class ReadyThenDown:
            async def get(self, name: str) -> str:
                calls["n"] += 1
                if calls["n"] == 1:
                    return _bundle(user="real")  # first call confirms readiness
                raise SecretStoreUnavailableError("p")  # later steady-state outage

        # First resolution succeeds and flips the process-level cold-start gate.
        await resolve_agent_json(self._AGENT_JSON, ReadyThenDown())  # type: ignore[arg-type]
        assert calls["n"] == 1

        # A second resolution that hits an outage must NOT re-enter the 30s
        # retry window — only the short warm ladder (1 call + 2 retries).
        with pytest.raises(SecretStoreUnavailableError):
            await resolve_agent_json(self._AGENT_JSON, ReadyThenDown())  # type: ignore[arg-type]
        assert calls["n"] == 1 + 3

    async def test_cold_start_wait_not_rearmed_after_not_found(
        self, monkeypatch
    ) -> None:
        # A definitive "not found" is proof the sidecar is up, just like a
        # success — it must arm the gate too, so a later outage in the same
        # worker process fails fast instead of re-entering the retry window.
        monkeypatch.setattr(
            "application_sdk.infrastructure._dapr.http.DAPR_COLD_START_MAX_WAIT_SECONDS",
            30.0,
        )
        monkeypatch.setattr(
            "application_sdk.infrastructure._dapr.http.DAPR_WARM_RETRY_DELAYS_SECONDS",
            (0.0, 0.0),
        )
        calls = {"n": 0}

        class ReadyButMissingThenDown:
            async def get(self, name: str) -> str:
                calls["n"] += 1
                if calls["n"] == 1:
                    raise SecretNotFoundError("p")  # confirms readiness
                raise SecretStoreUnavailableError("p")  # later steady-state outage

        with pytest.raises(CredentialNotFoundError):
            await resolve_agent_json(
                self._AGENT_JSON,
                ReadyButMissingThenDown(),  # type: ignore[arg-type]
            )
        assert calls["n"] == 1

        with pytest.raises(SecretStoreUnavailableError):
            await resolve_agent_json(
                self._AGENT_JSON,
                ReadyButMissingThenDown(),  # type: ignore[arg-type]
            )
        assert calls["n"] == 1 + 3  # warm ladder only — the gate was already armed


# ---------------------------------------------------------------------------
# _substitute — unit tests for the substitution step in isolation
# ---------------------------------------------------------------------------


class TestSubstitute:
    def test_root_level_ref_keys_are_replaced(self) -> None:
        agent = {"username": "user_ref", "password": "pass_ref"}
        bundle = {"user_ref": "real_user", "pass_ref": "real_pw"}
        assert _substitute(agent, bundle)[0] == {
            "username": "real_user",
            "password": "real_pw",
        }

    def test_literal_keys_are_skipped(self) -> None:
        agent = {"host": "h.example.com", "port": 5432, "username": "user_ref"}
        bundle = {"h.example.com": "SHOULD_NOT_WIN", "user_ref": "real_user"}
        assert _substitute(agent, bundle)[0] == {
            "host": "h.example.com",
            "port": 5432,
            "username": "real_user",
        }

    def test_non_string_values_pass_through(self) -> None:
        agent = {"port": 5432, "enabled": True, "username": "user_ref"}
        bundle = {"user_ref": "real_user"}
        assert _substitute(agent, bundle)[0] == {
            "port": 5432,
            "enabled": True,
            "username": "real_user",
        }

    def test_nested_extra_dict_is_walked_one_level(self) -> None:
        agent = {"extra": {"database": "db_ref", "pool_size": 10}}
        bundle = {"db_ref": "real_db"}
        assert _substitute(agent, bundle)[0] == {
            "extra": {"database": "real_db", "pool_size": 10}
        }

    def test_unreferenced_values_remain(self) -> None:
        agent = {"username": "user_ref"}
        bundle = {"other_ref": "other"}
        assert _substitute(agent, bundle)[0] == {"username": "user_ref"}


# ---------------------------------------------------------------------------
# expand_dotted_keys — unit tests for dotted-key collapse
# ---------------------------------------------------------------------------


class TestExpandDotted:
    def test_empty_dict(self) -> None:
        assert expand_dotted_keys({}) == {}

    def test_no_dotted_keys_passthrough(self) -> None:
        flat = {"host": "h", "port": 5432}
        assert expand_dotted_keys(flat) == {"host": "h", "port": 5432}

    def test_single_dot_collapses_to_one_nested_dict(self) -> None:
        flat = {"basic.username": "u", "basic.password": "p"}
        assert expand_dotted_keys(flat) == {"basic": {"username": "u", "password": "p"}}

    def test_multiple_roots(self) -> None:
        flat = {
            "basic.username": "u",
            "extra.database": "d",
            "extra.compiled_url": "url",
            "host": "h",
        }
        assert expand_dotted_keys(flat) == {
            "basic": {"username": "u"},
            "extra": {"database": "d", "compiled_url": "url"},
            "host": "h",
        }

    def test_deeply_nested(self) -> None:
        flat = {"a.b.c": 1, "a.b.d": 2, "a.e": 3}
        assert expand_dotted_keys(flat) == {"a": {"b": {"c": 1, "d": 2}, "e": 3}}

    def test_mixed_dotted_and_nested_root_merges(self) -> None:
        """If a non-dotted ``extra: {}`` and a dotted ``extra.foo: bar``
        both appear, they merge into one dict (non-dotted copied first).
        """
        flat = {"extra": {"database": "d"}, "extra.compiled_url": "url"}
        assert expand_dotted_keys(flat) == {
            "extra": {"database": "d", "compiled_url": "url"}
        }

    def test_dotted_key_conflicting_with_non_dict_root_is_dropped(self) -> None:
        """Pathological: ``extra: "string"`` then ``extra.foo: "bar"``.
        Non-dict root wins; dotted key is silently dropped.
        """
        flat = {"extra": "just-a-string", "extra.foo": "bar"}
        assert expand_dotted_keys(flat) == {"extra": "just-a-string"}


class TestSubstituteCountAndLog:
    """`_substitute` now reports how many fields resolved and logs literal fallbacks."""

    def test_counts_substituted_fields(self) -> None:
        out, n = _substitute(
            {"basic.username": "USER_REF", "host": "db.example"},
            {"USER_REF": "realuser"},
        )
        assert out["basic.username"] == "realuser"
        assert out["host"] == "db.example"  # not a ref-key, unchanged
        assert n == 1

    def test_zero_when_nothing_resolved(self) -> None:
        import unittest.mock as m

        with m.patch("application_sdk.credentials.agent.logger") as lg:
            out, n = _substitute({"basic.username": "MISSING_REF"}, {})
        assert out["basic.username"] == "MISSING_REF"  # literal kept
        assert n == 0
        # Info log fired for the not-found field, naming the field (not the value).
        joined = " ".join(str(c) for c in lg.info.call_args_list)
        assert "not found in secret store" in joined
        assert "basic.username" in joined


# ---------------------------------------------------------------------------
# A permission denial on the bundle fetch is the store owner's to fix
# ---------------------------------------------------------------------------


@pytest.fixture
def _no_infrastructure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(infra_context, "_infrastructure", None)


@pytest.mark.usefixtures("_no_infrastructure")
class TestBundleAccessDenied:
    def test_an_iam_denial_on_an_sdr_agent_is_the_customers_to_fix(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(constants, "ENABLE_ATLAN_UPLOAD", True)
        err = _bundle_store_error(
            "example-secret",
            SecretStoreAccessDeniedError("AccessDeniedException", retryable=False),
        )
        assert type(err) is SdrSecretStoreAccessDeniedError
        assert type(err).audience is Audience.USER
        assert err.effective_retryable is False
        assert err.suggested_action
        assert "AccessDeniedException" not in str(err)

    def test_the_sdr_denial_carries_the_secret_path_in_its_failure_evidence(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(constants, "ENABLE_ATLAN_UPLOAD", True)
        err = _bundle_store_error(
            "example-secret",
            SecretStoreAccessDeniedError("denied", retryable=False),
        )
        assert type(err) is SdrSecretStoreAccessDeniedError
        assert err.to_failure_details().evidence["secret_name"] == "example-secret"

    def test_an_iam_denial_on_a_hosted_worker_stays_the_platforms(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(constants, "ENABLE_ATLAN_UPLOAD", False)
        err = _bundle_store_error(
            "example-secret", SecretStoreAccessDeniedError("denied", retryable=False)
        )
        assert type(err) is SecretStoreAccessDeniedError
        assert type(err).audience is Audience.PLATFORM
        assert err.effective_retryable is False

    def test_a_plain_store_failure_is_still_a_generic_store_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(constants, "ENABLE_ATLAN_UPLOAD", True)
        err = _bundle_store_error(
            "example-secret", SecretStoreError("boom", retryable=True)
        )
        assert type(err) is SecretStoreError
        assert err.effective_retryable is True
