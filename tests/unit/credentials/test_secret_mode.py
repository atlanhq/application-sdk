"""The SDR deployment's declared secret mode (``ATLAN_SDR_SECRET_MODE``).

Unset must keep today's resolution exactly; ``enterprise`` / ``local`` refuse
a typed-in sensitive value; ``atlan_vault`` never reads a customer store and
refuses a store reference or unsealed sensitive values.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from application_sdk.contracts.events import (
    WorkerStartEventData,
    WorkerTokenRefreshEventData,
)
from application_sdk.credentials.agent import (
    ATLAN_VAULT_CHECK_NAME,
    check_secret_store_access,
    resolve_agent_credential,
)
from application_sdk.credentials.envelope import (
    ENVELOPE_KEY,
    KEY_SEED_ENV,
    PREVIOUS_KEY_SEED_ENV,
    AgentKeyPair,
    derive_key_pair,
    open_agent_spec,
    seal_v2,
    was_sealed,
)
from application_sdk.credentials.errors import CredentialRoutingError
from application_sdk.credentials.secret_mode import (
    SECRET_MODE_ENV,
    SecretMode,
    SecretModeViolationError,
    current_secret_mode,
    is_sensitive_field,
    parse_secret_mode,
    reported_secret_mode,
    sensitive_literal_fields,
)
from application_sdk.credentials.spec import AgentCredentialSpec
from application_sdk.errors.categories import Audience, FailureCategory
from application_sdk.testing.mocks import MockSecretStore
from tests.unit.credentials._agent_support import (  # noqa: F401
    _bundle,
    _no_bundle_fetch_retry,
    _store_with,
)

_SECRET = "unit-test-client-secret"
_CLIENT_ID = "oauth-client-unit-test"


@pytest.fixture(autouse=True)
def _undeclared(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(SECRET_MODE_ENV, raising=False)


def _mode(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv(SECRET_MODE_ENV, value)


@pytest.fixture
def worker_pair(monkeypatch: pytest.MonkeyPatch) -> AgentKeyPair:
    """A worker that holds an OAuth client secret, and the pair it derives."""
    monkeypatch.delenv(KEY_SEED_ENV, raising=False)
    monkeypatch.delenv(PREVIOUS_KEY_SEED_ENV, raising=False)
    monkeypatch.setenv("ATLAN_AUTH_CLIENT_ID", _CLIENT_ID)
    monkeypatch.setenv("ATLAN_AUTH_CLIENT_SECRET", _SECRET)
    monkeypatch.setattr(
        "application_sdk.credentials.envelope._is_sdr_agent", lambda: True
    )
    return derive_key_pair(_SECRET, client_id=_CLIENT_ID)


def _sealed(pair: AgentKeyPair, plain: dict[str, Any]) -> AgentCredentialSpec:
    advert = pair.advert()
    envelope = seal_v2(
        json.dumps(plain),
        public_key=advert["pub"],
        kem_public_key=advert["kem_pub"],
        kem_kid=advert["kem_kid"],
        agent_name=plain["agent-name"],
    )
    return AgentCredentialSpec.model_validate(
        {
            "agent-name": plain["agent-name"],
            "agent-type": "new-app-framework",
            ENVELOPE_KEY: envelope,
        }
    )


def _v2(**fields: Any) -> dict[str, Any]:
    return {
        "format": 2,
        "agent-name": "sdr-agent",
        "secret-manager": "awssecretmanager",
        "auth-type": "basic",
        "host": {"value": "db.example.com"},
        **fields,
    }


def _ref(name: str, key: str) -> dict[str, Any]:
    return {"valueFrom": {"secretKeyRef": {"name": name, "key": key}}}


def _legacy(**fields: Any) -> AgentCredentialSpec:
    return AgentCredentialSpec.model_validate(
        {
            "agent-name": "sdr-agent",
            "secret-manager": "awssecretmanager",
            "secret-path": "prod/db",
            "auth-type": "basic",
            "host": "db.example.com",
            **fields,
        }
    )


class _NoStore:
    """A store any read of which fails the test."""

    async def get(self, name: str) -> str:  # pragma: no cover - must not run
        raise AssertionError(f"secret store read in Atlan Vault mode: {name}")

    async def get_optional(self, name: str) -> str | None:  # pragma: no cover
        raise AssertionError(f"secret store read in Atlan Vault mode: {name}")


# ---------------------------------------------------------------------------
# The setting
# ---------------------------------------------------------------------------


class TestSetting:
    def test_unset_is_undeclared(self) -> None:
        assert current_secret_mode() is None
        assert reported_secret_mode() == ""

    @pytest.mark.parametrize(
        ("value", "mode"),
        [
            ("enterprise", SecretMode.ENTERPRISE),
            ("ENTERPRISE", SecretMode.ENTERPRISE),
            ("atlan_vault", SecretMode.ATLAN_VAULT),
            ("atlan-vault", SecretMode.ATLAN_VAULT),
            (" local ", SecretMode.LOCAL),
        ],
    )
    def test_values(
        self, monkeypatch: pytest.MonkeyPatch, value: str, mode: SecretMode
    ) -> None:
        _mode(monkeypatch, value)
        assert current_secret_mode() is mode
        assert reported_secret_mode() == mode.value

    def test_unknown_value_is_undeclared(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _mode(monkeypatch, "vaultish")
        assert current_secret_mode() is None
        assert reported_secret_mode() == ""
        assert parse_secret_mode("vaultish") is None

    def test_reported_on_lifecycle_events(self) -> None:
        start = WorkerStartEventData(
            application_name="a",
            deployment_name="d",
            task_queue="q",
            namespace="n",
            host="h",
            port="1",
            connection_string="h:1",
            max_concurrent_activities=1,
            workflow_count=1,
            activity_count=1,
            secret_mode="atlan_vault",
        )
        assert start.model_dump()["secret_mode"] == "atlan_vault"
        refresh = WorkerTokenRefreshEventData(
            application_name="a",
            deployment_name="d",
            force_refresh="true",
            token_expiry_time="0.0",
            time_until_expiry="0.0",
            refresh_timestamp="0.0",
        )
        assert refresh.model_dump()["secret_mode"] == ""


class TestSensitiveFields:
    @pytest.mark.parametrize(
        "path",
        ["password", "basic.password", "extra.private_key", "oauth.client_secret"],
    )
    def test_sensitive(self, path: str) -> None:
        assert is_sensitive_field(path)

    @pytest.mark.parametrize(
        "path", ["host", "basic.username", "extra.database", "token_url"]
    )
    def test_not_sensitive(self, path: str) -> None:
        assert not is_sensitive_field(path)

    def test_literals_skip_sourced_empty_and_file_refs(self) -> None:
        raw = {
            "basic.password": "hunter2",
            "basic.username": "svc",
            "extra": {"private_key": "objectstore://keys/k.pem", "token": ""},
            "api_key": "from-store",
        }
        assert sensitive_literal_fields(raw, {"api_key"}) == ["basic.password"]

    def test_violation_is_a_routing_refusal(self) -> None:
        # The preflight gate blocks on a CredentialRoutingError rather than
        # failing open, and the user owns the fix.
        err = SecretModeViolationError(message="m")
        assert isinstance(err, CredentialRoutingError)
        assert err.code == "INVALID_INPUT_SECRET_MODE"
        assert err.category is FailureCategory.INVALID_INPUT
        assert err.audience is Audience.USER


# ---------------------------------------------------------------------------
# Resolution
# ---------------------------------------------------------------------------


class TestUndeclared:
    async def test_legacy_literal_falls_through_as_today(self) -> None:
        store = _store_with(**{"prod/db": _bundle(user_ref="svc")})
        spec = _legacy(**{"basic.username": "user_ref", "basic.password": "hunter2"})
        resolved = await resolve_agent_credential(spec, store)
        assert resolved["username"] == "svc"
        assert resolved["password"] == "hunter2"

    async def test_declared_literal_password_is_kept(self) -> None:
        spec = AgentCredentialSpec.model_validate(
            _v2(**{"basic.password": {"value": "hunter2"}})
        )
        resolved = await resolve_agent_credential(spec, MockSecretStore())
        assert resolved["password"] == "hunter2"

    async def test_preflight_row_unchanged(self) -> None:
        store = _store_with(**{"prod/db": _bundle(other="x")})
        result = await check_secret_store_access(
            _legacy(**{"basic.password": "hunter2"}), store
        )
        assert result.check_name == "Secret store"
        assert not result.passed and not result.fatal
        assert result.message.startswith("Configured secret store is accessible")


@pytest.mark.parametrize("mode", ["enterprise", "local"])
class TestCustomerStoreModes:
    async def test_legacy_password_from_store_resolves(
        self, monkeypatch: pytest.MonkeyPatch, mode: str
    ) -> None:
        _mode(monkeypatch, mode)
        store = _store_with(**{"prod/db": _bundle(pw_ref="s3cr3t")})
        resolved = await resolve_agent_credential(
            _legacy(**{"basic.password": "pw_ref"}), store
        )
        assert resolved["password"] == "s3cr3t"

    async def test_legacy_typed_password_is_refused(
        self, monkeypatch: pytest.MonkeyPatch, mode: str
    ) -> None:
        _mode(monkeypatch, mode)
        store = _store_with(**{"prod/db": _bundle(other="x")})
        with pytest.raises(SecretModeViolationError) as info:
            await resolve_agent_credential(
                _legacy(**{"basic.password": "hunter2"}), store
            )
        assert "basic.password" in info.value.message
        assert "hunter2" not in info.value.message

    async def test_declared_typed_password_is_refused(
        self, monkeypatch: pytest.MonkeyPatch, mode: str
    ) -> None:
        _mode(monkeypatch, mode)
        spec = AgentCredentialSpec.model_validate(
            _v2(**{"basic.password": {"value": "hunter2"}})
        )
        with pytest.raises(SecretModeViolationError):
            await resolve_agent_credential(spec, MockSecretStore())

    async def test_declared_ref_resolves_and_literals_stay(
        self, monkeypatch: pytest.MonkeyPatch, mode: str
    ) -> None:
        _mode(monkeypatch, mode)
        store = MockSecretStore()
        store.set("prod/db", _bundle(password="s3cr3t"))
        spec = AgentCredentialSpec.model_validate(
            _v2(
                **{
                    "basic.username": {"value": "svc"},
                    "basic.password": _ref("prod/db", "password"),
                }
            )
        )
        resolved = await resolve_agent_credential(spec, store)
        assert (resolved["username"], resolved["password"]) == ("svc", "s3cr3t")

    async def test_preflight_row_fails_on_typed_password(
        self, monkeypatch: pytest.MonkeyPatch, mode: str
    ) -> None:
        _mode(monkeypatch, mode)
        store = _store_with(**{"prod/db": _bundle(user_ref="svc")})
        result = await check_secret_store_access(
            _legacy(**{"basic.username": "user_ref", "basic.password": "hunter2"}),
            store,
        )
        assert result.check_name == "Secret store"
        assert not result.passed and result.fatal and not result.store_down
        assert "basic.password" in result.message
        assert result.suggested_action

    async def test_preflight_row_passes_and_names_mode(
        self, monkeypatch: pytest.MonkeyPatch, mode: str
    ) -> None:
        _mode(monkeypatch, mode)
        store = _store_with(**{"prod/db": _bundle(pw_ref="s3cr3t")})
        result = await check_secret_store_access(
            _legacy(**{"basic.password": "pw_ref"}), store
        )
        assert result.passed
        assert result.message.startswith(SecretMode(mode).label)
        assert result.resolved is not None
        assert result.resolved["password"] == "s3cr3t"


class TestAtlanVault:
    async def test_sealed_values_resolve_without_a_store(
        self, monkeypatch: pytest.MonkeyPatch, worker_pair: AgentKeyPair
    ) -> None:
        _mode(monkeypatch, "atlan_vault")
        spec = _sealed(
            worker_pair,
            _v2(
                **{
                    "basic.username": {"value": "svc"},
                    "basic.password": {"value": "s3cr3t"},
                }
            ),
        )
        resolved = await resolve_agent_credential(spec, _NoStore())  # type: ignore[arg-type]
        assert (resolved["username"], resolved["password"]) == ("svc", "s3cr3t")
        assert await resolve_agent_credential(spec, None)

    async def test_opened_spec_still_counts_as_sealed(
        self, monkeypatch: pytest.MonkeyPatch, worker_pair: AgentKeyPair
    ) -> None:
        # A resolver behind the activity that opened the envelope gets the
        # opened spec; it must not read it as a plaintext delivery.
        _mode(monkeypatch, "atlan_vault")
        opened = open_agent_spec(
            _sealed(worker_pair, _v2(**{"basic.password": {"value": "s3cr3t"}}))
        )
        assert was_sealed(opened)
        resolved = await resolve_agent_credential(opened, None)
        assert resolved["password"] == "s3cr3t"

    async def test_unsealed_sensitive_value_is_refused(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _mode(monkeypatch, "atlan_vault")
        spec = AgentCredentialSpec.model_validate(
            _v2(**{"basic.password": {"value": "s3cr3t"}})
        )
        with pytest.raises(SecretModeViolationError) as info:
            await resolve_agent_credential(spec, None)
        assert "unsealed" in info.value.message

    async def test_unsealed_without_sensitive_values_resolves(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _mode(monkeypatch, "atlan_vault")
        spec = AgentCredentialSpec.model_validate(
            _v2(**{"basic.username": {"value": "svc"}})
        )
        resolved = await resolve_agent_credential(spec, None)
        assert resolved["username"] == "svc"

    @pytest.mark.parametrize(
        "spec",
        [
            pytest.param(
                lambda: AgentCredentialSpec.model_validate(
                    _v2(**{"basic.password": _ref("prod/db", "password")})
                ),
                id="declared-ref",
            ),
            pytest.param(
                lambda: _legacy(**{"basic.password": "pw_ref"}), id="secret-path"
            ),
        ],
    )
    async def test_customer_store_reference_is_refused(
        self, monkeypatch: pytest.MonkeyPatch, spec: Any
    ) -> None:
        _mode(monkeypatch, "atlan_vault")
        with pytest.raises(SecretModeViolationError) as info:
            await resolve_agent_credential(spec(), _NoStore())  # type: ignore[arg-type]
        assert "customer secret store" in info.value.message

    async def test_preflight_row_replaces_the_store_probe(
        self, monkeypatch: pytest.MonkeyPatch, worker_pair: AgentKeyPair
    ) -> None:
        _mode(monkeypatch, "atlan_vault")
        spec = _sealed(worker_pair, _v2(**{"basic.password": {"value": "s3cr3t"}}))
        result = await check_secret_store_access(spec, None)
        assert result.check_name == ATLAN_VAULT_CHECK_NAME
        assert result.passed and not result.fatal
        assert result.resolved is not None
        assert result.resolved["password"] == "s3cr3t"

    async def test_preflight_row_fails_on_store_reference(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _mode(monkeypatch, "atlan_vault")
        result = await check_secret_store_access(
            _legacy(**{"basic.password": "pw_ref"}),
            _NoStore(),  # type: ignore[arg-type]
        )
        assert result.check_name == ATLAN_VAULT_CHECK_NAME
        assert not result.passed and result.fatal and not result.store_down


# ---------------------------------------------------------------------------
# The SDR activities
# ---------------------------------------------------------------------------


class TestSdrSurface:
    def test_row_takes_the_result_name(self) -> None:
        from application_sdk.credentials.agent import SecretStoreCheckResult
        from application_sdk.execution._temporal.sdr import _secret_store_check_row

        row = _secret_store_check_row(
            SecretStoreCheckResult(
                passed=True,
                store_down=False,
                fatal=False,
                substituted=0,
                message="ok",
                check_name=ATLAN_VAULT_CHECK_NAME,
            )
        )
        assert row.name == ATLAN_VAULT_CHECK_NAME

    async def test_atlan_vault_resolves_with_no_secret_store(
        self, monkeypatch: pytest.MonkeyPatch, worker_pair: AgentKeyPair
    ) -> None:
        # test_auth / fetch_metadata: an Atlan Vault runtime may run without a
        # secretstore component at all.
        from unittest import mock

        from application_sdk.execution._temporal.sdr import SdrCredentialSource

        _mode(monkeypatch, "atlan_vault")
        spec = _sealed(worker_pair, _v2(**{"basic.password": {"value": "s3cr3t"}}))
        infra = mock.MagicMock()
        infra.secret_store = None
        with mock.patch(
            "application_sdk.execution._temporal.sdr.get_infrastructure",
            return_value=infra,
        ):
            resolved = await SdrCredentialSource(spec, []).resolve()
        pairs = {c.key: c.value for c in resolved.credentials}
        assert pairs["password"] == "s3cr3t"

    async def test_undeclared_still_needs_a_secret_store(self) -> None:
        from unittest import mock

        from application_sdk.errors.leaves import DependencyUnavailableError
        from application_sdk.execution._temporal.sdr import SdrCredentialSource

        infra = mock.MagicMock()
        infra.secret_store = None
        with (
            mock.patch(
                "application_sdk.execution._temporal.sdr.get_infrastructure",
                return_value=infra,
            ),
            pytest.raises(DependencyUnavailableError),
        ):
            await SdrCredentialSource(_legacy(**{"basic.password": "r"}), []).resolve()
