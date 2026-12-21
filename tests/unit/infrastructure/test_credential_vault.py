"""Unit tests for CredentialVault and DaprCredentialVault."""

from __future__ import annotations

import hashlib
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import msgspec
import pytest

from application_sdk.errors.leaves import ColdStartRaceError, InvalidInputError
from application_sdk.infrastructure._dapr.credential_vault import (
    DaprCredentialVault,
    _resolve_credentials,
)
from application_sdk.infrastructure._secret_utils import (
    process_secret_data as _process_secret_data,
)
from application_sdk.infrastructure.credential_vault import (
    CredentialConfigNotFoundError,
    CredentialVaultError,
)
from application_sdk.infrastructure.secrets import SecretStoreError
from tests.unit.infrastructure._credential_vault_fakes import (
    binding_500 as _binding_500,
)
from tests.unit.infrastructure._credential_vault_fakes import (
    vault_sleep as _vault_sleep,
)
from tests.unit.private_stdlib import private_stdlib

# ---------------------------------------------------------------------------
# _process_secret_data
# ---------------------------------------------------------------------------


class TestProcessSecretData:
    def test_multi_key_dict_returned_as_is(self) -> None:
        data = {"a": "1", "b": "2"}
        assert _process_secret_data(data) == data

    def test_single_key_with_json_dict_value_is_unwrapped(self) -> None:
        nested = {"username": "u", "password": "p"}
        result = _process_secret_data({"data": msgspec.json.encode(nested).decode()})
        assert result == nested

    def test_single_key_plain_value_returned_as_is(self) -> None:
        result = _process_secret_data({"key": "value"})
        assert result == {"key": "value"}

    def test_scalar_map_container_coerced_to_dict(self) -> None:
        """Verify collections.abc.Mapping inputs are accepted."""
        import collections

        class FakeMapping(collections.abc.Mapping):
            def __init__(self, d: dict) -> None:
                self._d = d

            def __getitem__(self, k: str) -> Any:
                return self._d[k]

            def __iter__(self):
                return iter(self._d)

            def __len__(self) -> int:
                return len(self._d)

        result = _process_secret_data(FakeMapping({"k": "v"}))
        assert result == {"k": "v"}


# ---------------------------------------------------------------------------
# _resolve_credentials
# ---------------------------------------------------------------------------


class TestResolveCredentials:
    def test_simple_substitution(self) -> None:
        config = {"host": "db.example.com", "password": "pass_key"}
        secrets = {"pass_key": "actual_pass"}
        result = _resolve_credentials(config, secrets)
        assert result["password"] == "actual_pass"
        assert result["host"] == "db.example.com"

    def test_extra_field_substitution(self) -> None:
        config = {"host": "h", "extra": {"ssl_cert": "cert_key"}}
        secrets = {"cert_key": "-----BEGIN CERT-----"}
        result = _resolve_credentials(config, secrets)
        assert result["extra"]["ssl_cert"] == "-----BEGIN CERT-----"

    def test_no_matching_key_leaves_original(self) -> None:
        config = {"password": "literal_password"}
        result = _resolve_credentials(config, {"unrelated": "val"})
        assert result["password"] == "literal_password"

    def test_returns_deep_copy(self) -> None:
        config = {"k": "ref"}
        secrets = {"ref": "resolved"}
        result = _resolve_credentials(config, secrets)
        result["k"] = "mutated"
        # Original config must be unmodified.
        assert config["k"] == "ref"


# ---------------------------------------------------------------------------
# DaprCredentialVault.get_credentials (mocked Dapr)
# ---------------------------------------------------------------------------


def _make_mock_dapr_client(
    config_bytes: bytes | None,
    secret_data: dict[str, str],
) -> MagicMock:
    """Build a mock AsyncDaprClient that returns *config_bytes* on invoke_binding
    and *secret_data* on get_secret."""
    from application_sdk.infrastructure._dapr.http import BindingResult

    mock_client = MagicMock()

    # Binding response — AsyncDaprClient returns BindingResult (pydantic model)
    mock_client.invoke_binding = AsyncMock(
        return_value=BindingResult(data=config_bytes, metadata={})
    )

    # Secret response — AsyncDaprClient returns dict directly
    mock_client.get_secret = AsyncMock(return_value=secret_data)

    return mock_client


class TestDaprCredentialVaultGetCredentials:
    """Tests for DaprCredentialVault.get_credentials with mocked Dapr."""

    def _make_vault(self, mock_client: MagicMock) -> DaprCredentialVault:
        return DaprCredentialVault(
            mock_client,
            upstream_binding_name="upstream-objectstore",
            secret_store_name="secretstore",
        )

    async def test_direct_multi_key_mode(self) -> None:
        """DIRECT source + multi-key bundle → bundle merged into config."""
        config = {"credentialSource": "direct", "host": "db.example.com"}
        mock_client = _make_mock_dapr_client(
            config_bytes=msgspec.json.encode(config),
            secret_data={"password": "secret_pass"},
        )
        with patch("application_sdk.constants.DEPLOYMENT_NAME", "production"):
            vault = self._make_vault(mock_client)
            result = await vault.get_credentials("my-guid")

        assert result["host"] == "db.example.com"
        assert result["password"] == "secret_pass"

    async def test_missing_config_raises_credential_vault_error(self) -> None:
        """No config bytes → _fetch_credential_config raises CredentialVaultError."""
        mock_client = _make_mock_dapr_client(
            config_bytes=None,
            secret_data={},
        )
        with (
            patch("application_sdk.constants.DEPLOYMENT_NAME", "production"),
            _vault_sleep(),
        ):
            vault = self._make_vault(mock_client)
            with pytest.raises(CredentialVaultError):
                await vault.get_credentials("ghost-guid")

    async def test_local_env_skips_secret_fetch(self) -> None:
        """In LOCAL_ENVIRONMENT, _get_secret returns {} so no Dapr secret call is made."""
        config = {"credentialSource": "direct", "user": "admin"}
        mock_client = _make_mock_dapr_client(
            config_bytes=msgspec.json.encode(config),
            secret_data={"password": "should_not_appear"},
        )
        with patch("application_sdk.constants.DEPLOYMENT_NAME", "local"):
            vault = self._make_vault(mock_client)
            result = await vault.get_credentials("my-guid")

        # Secret should not be fetched in local env
        mock_client.get_secret.assert_not_called()
        assert result["user"] == "admin"

    async def test_guid_passed_as_string_not_dict(self) -> None:
        """Regression: get_credentials must receive the GUID string directly."""
        captured: list[str] = []
        config = {"credentialSource": "direct"}
        mock_client = _make_mock_dapr_client(
            config_bytes=msgspec.json.encode(config),
            secret_data={},
        )
        original_fetch = DaprCredentialVault._fetch_credential_config

        async def _capturing_fetch(self_: Any, guid: str) -> dict[str, Any]:
            captured.append(guid)
            return await original_fetch(self_, guid)

        with (
            patch.object(
                DaprCredentialVault, "_fetch_credential_config", _capturing_fetch
            ),
            patch("application_sdk.constants.DEPLOYMENT_NAME", "local"),
        ):
            vault = self._make_vault(mock_client)
            await vault.get_credentials("abc-123")

        assert captured == ["abc-123"], f"Expected string guid, got: {captured}"

    async def test_vault_error_on_binding_failure(self) -> None:
        """Dapr binding error → wrapped in CredentialVaultError."""
        mock_client = MagicMock()
        mock_client.invoke_binding = AsyncMock(
            side_effect=RuntimeError("Dapr unavailable")
        )

        vault = self._make_vault(mock_client)
        with pytest.raises(CredentialVaultError):
            await vault.get_credentials("bad-guid")

    async def test_agent_multi_key_mode_with_secret_path(self) -> None:
        """AGENT source + secret-path → fetches multi-key bundle via secret-path key."""
        config = {
            "credentialSource": "agent",
            "secret-path": "apps/myapp/creds/my-secret",
            "host": "host_ref",
        }
        mock_client = _make_mock_dapr_client(
            config_bytes=msgspec.json.encode(config),
            secret_data={"host_ref": "db.example.com"},
        )
        with patch("application_sdk.constants.DEPLOYMENT_NAME", "production"):
            vault = self._make_vault(mock_client)
            result = await vault.get_credentials("my-guid")

        # AGENT mode: _resolve_credentials substitutes host_ref → db.example.com
        assert result["host"] == "db.example.com"
        # Secret was fetched with the secret-path key, not the GUID
        mock_client.get_secret.assert_called_once_with(
            store_name="secretstore",
            key="apps/myapp/creds/my-secret",
        )

    async def test_agent_single_key_mode(self) -> None:
        """AGENT source without secret-path → single-key mode (one lookup per field).

        In single-key mode each config field value is used as a secret key.
        _fetch_single_key_secrets collects results keyed by the secret's own key
        names so that _resolve_credentials can substitute config field values that
        equal a collected key.  The secret store must therefore return the resolved
        value under the same key that appears as the config field's value.
        """
        config = {
            "credentialSource": "agent",
            "password": "secret_key_ref",
        }
        # Secret is stored as {"secret_key_ref": "actual_password"} so that
        # _resolve_credentials can match config["password"] == "secret_key_ref".
        mock_client = _make_mock_dapr_client(
            config_bytes=msgspec.json.encode(config),
            secret_data={"secret_key_ref": "actual_password"},
        )
        with patch("application_sdk.constants.DEPLOYMENT_NAME", "production"):
            vault = self._make_vault(mock_client)
            result = await vault.get_credentials("my-guid")

        assert result.get("password") == "actual_password"

    async def test_agent_single_key_mode_outage_raises_not_silently_swallowed(
        self, deterministic_dapr_cold_start_deadline
    ) -> None:
        """Single-key mode must not silently proceed with an incomplete
        credential when the secret store genuinely never answers — that's
        the same swallow already fixed for multi-key mode (see
        test_persistent_transient_failure_raises_not_silently_swallowed);
        single-key probing must still fail loudly on an exhausted
        cold-start outage rather than treating it like a non-secret field."""
        config = {
            "credentialSource": "agent",
            "password": "secret_key_ref",
        }
        mock_client = _make_mock_dapr_client(
            config_bytes=msgspec.json.encode(config), secret_data={}
        )
        mock_client.get_secret = AsyncMock(
            side_effect=httpx.ConnectError("all connection attempts failed")
        )

        with patch("application_sdk.constants.DEPLOYMENT_NAME", "production"):
            vault = self._make_vault(mock_client)
            with pytest.raises(CredentialVaultError) as exc_info:
                await vault.get_credentials("my-guid")

        # The raw ref-key must not survive into the outer CredentialVaultError's
        # message — it's rebuilt with a hashed label before propagating out of
        # _try_fetch, not the original SecretStoreUnavailableError("secret_key_ref").
        assert "secret_key_ref" not in str(exc_info.value)

    async def test_single_key_refusal_keeps_value_without_leaking_ref_key(
        self,
    ) -> None:
        """A definitive (non-cold-start) rejection during single-key probing
        of an agent-sourced config keeps the value (FND-4407 bridge: the store
        is the customer's SDR store, and the probe can't tell a plain value
        from a ref-key), and the WARNING log never leaks the raw ref-key."""
        ref_key = "SNOWFLAKE_PROD_PASSWORD"
        expected_hash = hashlib.sha256(ref_key.encode()).hexdigest()[:8]
        config = {"credentialSource": "agent", "password": ref_key}

        req = httpx.Request("GET", "http://localhost/secret")
        resp = httpx.Response(403, request=req)
        mock_client = _make_mock_dapr_client(
            config_bytes=msgspec.json.encode(config), secret_data={}
        )
        mock_client.get_secret = AsyncMock(
            side_effect=httpx.HTTPStatusError("forbidden", request=req, response=resp)
        )

        with (
            patch("application_sdk.constants.DEPLOYMENT_NAME", "production"),
            patch(
                "application_sdk.infrastructure._single_key_probe.logger"
            ) as mock_logger,
        ):
            vault = self._make_vault(mock_client)
            credentials = await vault.get_credentials("my-guid")

        assert credentials["password"] == ref_key  # kept as entered

        logged = " ".join(
            str(arg) for call in mock_logger.warning.call_args_list for arg in call.args
        )
        assert ref_key not in logged
        assert f"sha256:{expected_hash}" in logged

    async def test_guid_validation_rejects_path_traversal(self) -> None:
        """GUIDs with unsafe characters (e.g. '../') raise a non-retryable
        InvalidInputError immediately, not a retryable vault outage."""
        mock_client = _make_mock_dapr_client(config_bytes=b"", secret_data={})
        vault = self._make_vault(mock_client)

        with pytest.raises(InvalidInputError, match="Invalid credential GUID") as exc:
            await vault.get_credentials("../../etc/passwd")

        assert not isinstance(exc.value, CredentialVaultError)
        assert exc.value.effective_retryable is False
        assert exc.value.field == "credential_guid"

    @pytest.mark.parametrize("guid", ["valid-prefix/injected", "valid-guid\n"])
    async def test_guid_validation_rejects_unsafe_character(self, guid: str) -> None:
        """A slash or a trailing newline is rejected before any network call."""
        mock_client = _make_mock_dapr_client(config_bytes=b"", secret_data={})
        vault = self._make_vault(mock_client)

        with pytest.raises(InvalidInputError, match="Invalid credential GUID"):
            await vault.get_credentials(guid)

        mock_client.invoke_binding.assert_not_called()


# ---------------------------------------------------------------------------
# DaprCredentialVault._get_secret cold-start retry / classification
# ---------------------------------------------------------------------------


class TestDaprCredentialVaultColdStartRetry:
    """The GUID/vault path races the same cold Dapr sidecar the bundle/named
    paths do, and must retry a transient failure rather than silently
    treating it as an absent bundle (a cold-start race here used to look
    identical to "no secret", degrading to an incomplete credential)."""

    def _make_vault(self, mock_client: MagicMock) -> DaprCredentialVault:
        return DaprCredentialVault(
            mock_client,
            upstream_binding_name="upstream-objectstore",
            secret_store_name="secretstore",
        )

    async def test_transient_failure_is_retried_then_succeeds(
        self, fast_dapr_cold_start_retry
    ) -> None:
        calls = {"n": 0}

        async def _cold_then_ready(*, store_name: str, key: str) -> dict[str, str]:
            calls["n"] += 1
            if calls["n"] < 3:
                raise httpx.ConnectError("all connection attempts failed")
            return {"password": "secret_pass"}

        mock_client = _make_mock_dapr_client(config_bytes=b"{}", secret_data={})
        mock_client.get_secret = AsyncMock(side_effect=_cold_then_ready)

        with patch("application_sdk.constants.DEPLOYMENT_NAME", "production"):
            vault = self._make_vault(mock_client)
            result = await vault._get_secret("my-guid")

        assert result == {"password": "secret_pass"}
        assert calls["n"] == 3

    async def test_component_name_override_gets_its_own_gate(
        self, fast_dapr_cold_start_retry
    ) -> None:
        """A ``component_name`` override is a different Dapr store; its answer
        must not arm the default secret store's gate, or the default store's
        own cold start would skip its wait."""
        import application_sdk.infrastructure._dapr.http as http_mod

        mock_client = _make_mock_dapr_client(
            config_bytes=b"{}", secret_data={"password": "p"}
        )
        with patch("application_sdk.constants.DEPLOYMENT_NAME", "production"):
            vault = self._make_vault(mock_client)
            await vault._get_secret("my-guid", component_name="other-store")

        assert http_mod._dapr_component_confirmed_ready == {"other-store"}

    async def test_default_store_shares_the_secret_store_gate(
        self, fast_dapr_cold_start_retry
    ) -> None:
        import application_sdk.infrastructure._dapr.http as http_mod
        from application_sdk.infrastructure import DAPR_SECRET_STORE_COMPONENT

        mock_client = _make_mock_dapr_client(
            config_bytes=b"{}", secret_data={"password": "p"}
        )
        with patch("application_sdk.constants.DEPLOYMENT_NAME", "production"):
            vault = self._make_vault(mock_client)
            await vault._get_secret("my-guid")

        assert http_mod._dapr_component_confirmed_ready == {DAPR_SECRET_STORE_COMPONENT}

    async def test_secretstore_cold_start_not_masked_by_binding_success(
        self, fast_dapr_cold_start_retry
    ) -> None:
        """The upstream object-store binding and the secret store are
        distinct Dapr components racing the same cold sidecar independently
        — the binding's config-fetch answering immediately (e.g. it happened
        to finish initializing first) must not arm the secret store's gate
        too. Exercises the full get_credentials() flow, where both steps
        run in the same call."""
        config = {"credentialSource": "direct", "host": "db.example.com"}
        calls = {"n": 0}

        async def _cold_then_ready(*, store_name: str, key: str) -> dict[str, str]:
            calls["n"] += 1
            if calls["n"] < 3:
                raise httpx.ConnectError("all connection attempts failed")
            return {"password": "secret_pass"}

        # Config-fetch (binding) succeeds immediately — this alone must not
        # arm the secret store's cold-start gate.
        mock_client = _make_mock_dapr_client(
            config_bytes=msgspec.json.encode(config), secret_data={}
        )
        mock_client.get_secret = AsyncMock(side_effect=_cold_then_ready)

        with patch("application_sdk.constants.DEPLOYMENT_NAME", "production"):
            vault = self._make_vault(mock_client)
            result = await vault.get_credentials("my-guid")

        assert result["password"] == "secret_pass"
        assert calls["n"] == 3

    async def test_persistent_transient_failure_raises_not_silently_swallowed(
        self, deterministic_dapr_cold_start_deadline
    ) -> None:
        config = {"credentialSource": "direct", "host": "db.example.com"}
        mock_client = _make_mock_dapr_client(
            config_bytes=msgspec.json.encode(config), secret_data={}
        )
        mock_client.get_secret = AsyncMock(
            side_effect=httpx.ConnectError("all connection attempts failed")
        )

        with patch("application_sdk.constants.DEPLOYMENT_NAME", "production"):
            vault = self._make_vault(mock_client)
            # Prior behavior: this silently proceeded with secret_data={}.
            # A persistent cold-start-shaped failure must surface as a real
            # error instead of degrading to an incomplete credential.
            with pytest.raises(CredentialVaultError):
                await vault.get_credentials("my-guid")

    async def test_4xx_rejection_is_not_retried(self, monkeypatch) -> None:
        monkeypatch.setattr(
            "application_sdk.infrastructure._dapr.http.DAPR_COLD_START_MAX_WAIT_SECONDS",
            30.0,
        )
        config = {"credentialSource": "direct", "host": "db.example.com"}
        req = httpx.Request("GET", "http://localhost/secret")
        resp = httpx.Response(403, request=req)
        calls = {"n": 0}

        async def _forbidden(*, store_name: str, key: str) -> dict[str, str]:
            calls["n"] += 1
            raise httpx.HTTPStatusError("forbidden", request=req, response=resp)

        mock_client = _make_mock_dapr_client(
            config_bytes=msgspec.json.encode(config), secret_data={}
        )
        mock_client.get_secret = AsyncMock(side_effect=_forbidden)

        with patch("application_sdk.constants.DEPLOYMENT_NAME", "production"):
            vault = self._make_vault(mock_client)
            with pytest.raises(SecretStoreError) as exc_info:
                await vault.get_credentials("my-guid")

        # A definitive rejection fails fast — never retried — and leaves the
        # vault as the classifier's non-retryable rejection, not as a
        # retryable CredentialVaultError outage (FND-6192).
        assert calls["n"] == 1
        assert not isinstance(exc_info.value, CredentialVaultError)
        assert exc_info.value.effective_retryable is False

    async def test_definitively_absent_bundle_proceeds_with_empty_secrets(
        self,
    ) -> None:
        """An empty-but-200 response is a genuine "no secret" — not an error."""
        config = {"credentialSource": "direct", "host": "db.example.com"}
        mock_client = _make_mock_dapr_client(
            config_bytes=msgspec.json.encode(config), secret_data={}
        )

        with patch("application_sdk.constants.DEPLOYMENT_NAME", "production"):
            vault = self._make_vault(mock_client)
            result = await vault.get_credentials("my-guid")

        assert result["host"] == "db.example.com"
        assert "password" not in result

    async def test_genuinely_missing_bundle_proceeds_with_empty_secrets(self) -> None:
        """Dapr's real shape for a genuinely-missing key is NOT an empty-200
        response — it's HTTP 500 with errorCode=ERR_SECRET_GET (see
        classify_secret_fetch_error's docstring, verified against a live
        sidecar). An AGENT-source credential's secret-path bundle is
        explicitly optional ("not every credential has one" — see
        get_credentials's MULTI_KEY branch), so this must proceed with an
        empty secret dict exactly like the empty-200 case above, not raise.
        Regression test: this shape used to escalate to CredentialVaultError
        because classify_secret_fetch_error returned a generic
        SecretStoreError for it, which _get_secret's `except
        SecretNotFoundError: return {}` never caught."""
        config = {
            "credentialSource": "agent",
            "secret-path": "bundle/path",
            "host": "db.example.com",
        }
        req = httpx.Request("GET", "http://localhost/secret")
        resp = httpx.Response(
            500,
            request=req,
            json={
                "errorCode": "ERR_SECRET_GET",
                "message": "failed getting secret with key bundle/path from "
                "secret store secretstore: secret bundle/path not found",
            },
        )
        mock_client = _make_mock_dapr_client(
            config_bytes=msgspec.json.encode(config), secret_data={}
        )
        mock_client.get_secret = AsyncMock(
            side_effect=httpx.HTTPStatusError(
                "internal error", request=req, response=resp
            )
        )

        with patch("application_sdk.constants.DEPLOYMENT_NAME", "production"):
            vault = self._make_vault(mock_client)
            result = await vault.get_credentials("my-guid")

        assert result["host"] == "db.example.com"
        assert "password" not in result

    async def test_absent_ref_key_logs_label_only_at_debug(self) -> None:
        """FND-4279: an absent single-key probe is an expected answer, logged
        at DEBUG with the hashed label only — no WARNING, no exc_info (the
        exception's str() and chained httpx URL both carry the raw key)."""
        ref_key = "SNOWFLAKE_PROD_PASSWORD"
        expected_hash = hashlib.sha256(ref_key.encode()).hexdigest()[:8]
        config = {"credentialSource": "agent", "password": ref_key}
        req = httpx.Request("GET", f"http://localhost/v1.0/secrets/store/{ref_key}")
        resp = httpx.Response(
            500,
            request=req,
            json={
                "errorCode": "ERR_SECRET_GET",
                "message": f"failed getting secret with key {ref_key} from "
                f"secret store secretstore: secret {ref_key} not found",
            },
        )
        mock_client = _make_mock_dapr_client(
            config_bytes=msgspec.json.encode(config), secret_data={}
        )
        mock_client.get_secret = AsyncMock(
            side_effect=httpx.HTTPStatusError(
                f"Server error for url {req.url}", request=req, response=resp
            )
        )

        with (
            patch("application_sdk.constants.DEPLOYMENT_NAME", "production"),
            patch(
                "application_sdk.infrastructure._dapr.credential_vault.logger"
            ) as mock_logger,
        ):
            vault = self._make_vault(mock_client)
            await vault.get_credentials("my-guid")

        mock_logger.warning.assert_not_called()
        absent_calls = [
            call
            for call in mock_logger.debug.call_args_list
            if "definitively absent" in call.args[0]
        ]
        assert len(absent_calls) == 1
        assert absent_calls[0].args[1] == f"sha256:{expected_hash}"
        assert "exc_info" not in absent_calls[0].kwargs
        every_call = mock_logger.method_calls
        assert ref_key not in " ".join(str(c) for c in every_call)


# ---------------------------------------------------------------------------
# DaprCredentialVault._fetch_credential_config cold-start retry / classification
# ---------------------------------------------------------------------------


class TestFetchCredentialConfigColdStartRetry:
    """The config-fetch step is typically the *first* Dapr call
    get_credentials() makes, racing the identical cold sidecar the
    secret-fetch step does. A transient failure here must be retried and
    tagged ColdStartRaceError, not collapsed into the same BindingError the
    (still-current) "no config found" case produces — see the sibling
    tests in TestDaprCredentialVaultGetCredentials for that latter case."""

    def _make_vault(self, mock_client: MagicMock) -> DaprCredentialVault:
        return DaprCredentialVault(
            mock_client,
            upstream_binding_name="upstream-objectstore",
            secret_store_name="secretstore",
        )

    async def test_transient_failure_is_retried_then_succeeds(
        self, fast_dapr_cold_start_retry
    ) -> None:
        from application_sdk.infrastructure._dapr.http import BindingResult

        config = {"credentialSource": "direct", "host": "db.example.com"}
        calls = {"n": 0}

        async def _cold_then_ready(
            *, binding_name: str, operation: str, data: bytes, metadata: dict[str, str]
        ) -> BindingResult:
            calls["n"] += 1
            if calls["n"] < 3:
                raise httpx.ConnectError("all connection attempts failed")
            return BindingResult(data=msgspec.json.encode(config), metadata={})

        mock_client = _make_mock_dapr_client(config_bytes=b"{}", secret_data={})
        mock_client.invoke_binding = AsyncMock(side_effect=_cold_then_ready)

        with patch("application_sdk.constants.DEPLOYMENT_NAME", "production"):
            vault = self._make_vault(mock_client)
            result = await vault.get_credentials("my-guid")

        assert result["host"] == "db.example.com"
        assert calls["n"] == 3

    async def test_persistent_transient_failure_tags_cold_start_cause(
        self, deterministic_dapr_cold_start_deadline
    ) -> None:
        """A cold-start race here must NOT be indistinguishable from a
        genuinely-missing config — the resolver keys off `.cause` being a
        ColdStartRaceError to avoid misreporting a retryable platform outage
        as a non-retryable "credential not found"."""
        mock_client = _make_mock_dapr_client(config_bytes=b"{}", secret_data={})
        mock_client.invoke_binding = AsyncMock(
            side_effect=httpx.ConnectError("all connection attempts failed")
        )

        with patch("application_sdk.constants.DEPLOYMENT_NAME", "production"):
            vault = self._make_vault(mock_client)
            with pytest.raises(CredentialVaultError) as exc_info:
                await vault.get_credentials("my-guid")

        assert isinstance(exc_info.value.cause, ColdStartRaceError)

    async def test_5xx_transient_failure_tags_cold_start_cause(
        self, deterministic_dapr_cold_start_deadline
    ) -> None:
        """A bare 5xx on the *binding* fetch is unambiguously cold-start-shaped
        (unlike the secrets API, a missing config blob is a successful
        response with empty data, not a 5xx — see is_dapr_transport_unavailable's
        docstring) — it must be retried and tagged ColdStartRaceError via
        is_dapr_transport_unavailable, exactly like a bare ConnectError."""
        req = httpx.Request("POST", "http://localhost/bindings/upstream-objectstore")
        resp = httpx.Response(503, request=req)
        mock_client = _make_mock_dapr_client(config_bytes=b"{}", secret_data={})
        mock_client.invoke_binding = AsyncMock(
            side_effect=httpx.HTTPStatusError(
                "service unavailable", request=req, response=resp
            )
        )

        with patch("application_sdk.constants.DEPLOYMENT_NAME", "production"):
            vault = self._make_vault(mock_client)
            with pytest.raises(CredentialVaultError) as exc_info:
                await vault.get_credentials("my-guid")

        assert isinstance(exc_info.value.cause, ColdStartRaceError)

    async def test_4xx_rejection_is_not_retried(self, monkeypatch) -> None:
        monkeypatch.setattr(
            "application_sdk.infrastructure._dapr.http.DAPR_COLD_START_MAX_WAIT_SECONDS",
            30.0,
        )
        req = httpx.Request("POST", "http://localhost/bindings/upstream-objectstore")
        resp = httpx.Response(403, request=req)
        calls = {"n": 0}

        async def _forbidden(**kwargs: Any) -> Any:
            calls["n"] += 1
            raise httpx.HTTPStatusError("forbidden", request=req, response=resp)

        mock_client = _make_mock_dapr_client(config_bytes=b"{}", secret_data={})
        mock_client.invoke_binding = AsyncMock(side_effect=_forbidden)

        with patch("application_sdk.constants.DEPLOYMENT_NAME", "production"):
            vault = self._make_vault(mock_client)
            with pytest.raises(CredentialVaultError) as exc_info:
                await vault.get_credentials("my-guid")

        # A definitive rejection fails fast — never retried — and is not
        # tagged as a cold-start race.
        assert calls["n"] == 1
        assert not isinstance(exc_info.value.cause, ColdStartRaceError)

    async def test_a_credential_read_failure_names_an_empty_cause_by_type(
        self, monkeypatch
    ) -> None:
        """``str(httpx.ReadError(""))`` is empty; the message must still say
        what failed instead of ending in a bare colon."""
        monkeypatch.setattr(
            "application_sdk.infrastructure._dapr.http._dapr_component_confirmed_ready",
            {"upstream-binding"},
        )
        monkeypatch.setattr(
            "application_sdk.infrastructure._dapr.credential_vault.DAPR_UPSTREAM_BINDING_COMPONENT",
            "upstream-binding",
        )
        mock_client = _make_mock_dapr_client(config_bytes=b"{}", secret_data={})
        mock_client.invoke_binding = AsyncMock(side_effect=httpx.ReadError(""))

        with (
            patch("application_sdk.constants.DEPLOYMENT_NAME", "production"),
            private_stdlib(
                "application_sdk.infrastructure._dapr.http", "asyncio"
            ) as local_asyncio,
            patch.object(local_asyncio, "sleep", AsyncMock()),
        ):
            vault = self._make_vault(mock_client)
            with pytest.raises(CredentialVaultError) as exc_info:
                await vault.get_credentials("example-guid")

        message = str(exc_info.value.cause)
        assert "ReadError" in message
        assert not message.rstrip().endswith(":")


# ---------------------------------------------------------------------------
# _get_local_secret tests
# ---------------------------------------------------------------------------


class TestGetLocalSecret:
    """Tests for DaprCredentialVault._get_local_secret."""

    def _make_vault(self) -> DaprCredentialVault:
        mock_client = MagicMock()
        return DaprCredentialVault(
            mock_client,
            upstream_binding_name="upstream-objectstore",
            secret_store_name="secretstore",
        )

    def test_happy_path_returns_secret_dict(self, tmp_path, monkeypatch):
        """Create secrets.json with a key, verify _get_local_secret returns it."""
        secrets_dir = tmp_path / "local" / "dapr" / "secrets"
        secrets_dir.mkdir(parents=True)
        secrets_file = secrets_dir / "secrets.json"
        secrets_data = {
            "my-guid": {"username": "admin", "password": "secret"},
            "other-guid": {"api_key": "xyz"},
        }
        secrets_file.write_text(msgspec.json.encode(secrets_data).decode())

        vault = self._make_vault()
        monkeypatch.chdir(tmp_path)
        result = vault._get_local_secret("my-guid")

        assert result == {"username": "admin", "password": "secret"}

    def test_missing_key_returns_empty_dict(self, tmp_path, monkeypatch):
        """Key not in secrets.json returns {}."""
        secrets_dir = tmp_path / "local" / "dapr" / "secrets"
        secrets_dir.mkdir(parents=True)
        secrets_file = secrets_dir / "secrets.json"
        secrets_file.write_text(
            msgspec.json.encode({"other-guid": {"key": "val"}}).decode()
        )

        vault = self._make_vault()
        monkeypatch.chdir(tmp_path)
        result = vault._get_local_secret("nonexistent-guid")

        assert result == {}

    def test_missing_file_returns_empty_dict(self, tmp_path, monkeypatch):
        """secrets.json doesn't exist returns {}."""
        vault = self._make_vault()
        monkeypatch.chdir(tmp_path)
        result = vault._get_local_secret("any-guid")

        assert result == {}

    def test_malformed_json_returns_empty_dict(self, tmp_path, monkeypatch):
        """secrets.json has invalid JSON returns {}."""
        secrets_dir = tmp_path / "local" / "dapr" / "secrets"
        secrets_dir.mkdir(parents=True)
        secrets_file = secrets_dir / "secrets.json"
        secrets_file.write_text("NOT VALID JSON {{{")

        vault = self._make_vault()
        monkeypatch.chdir(tmp_path)
        result = vault._get_local_secret("my-guid")

        assert result == {}

    async def test_get_secret_uses_local_secret_in_local_env(
        self, tmp_path, monkeypatch
    ):
        """When DEPLOYMENT_NAME == LOCAL_ENVIRONMENT, _get_secret calls _get_local_secret."""
        secrets_dir = tmp_path / "local" / "dapr" / "secrets"
        secrets_dir.mkdir(parents=True)
        secrets_file = secrets_dir / "secrets.json"
        secrets_file.write_text(
            msgspec.json.encode(
                {"my-guid": {"username": "local-user", "password": "local-pass"}}
            ).decode()
        )

        vault = self._make_vault()
        monkeypatch.chdir(tmp_path)
        with patch("application_sdk.constants.DEPLOYMENT_NAME", "local"):
            result = await vault._get_secret("my-guid")

        assert result == {"username": "local-user", "password": "local-pass"}


class TestSingleKeyProbeConcurrency:
    """Single-key vault probes must overlap, stay bounded, and merge
    deterministically (BLDX-1594).

    A probe that misses pays a full Dapr retry ladder, because Dapr answers
    "no such key" with a 500 the transport retries blind. Serial probing
    therefore cost *ladder x number of non-secret fields*.
    """

    @staticmethod
    def _vault(get_secret) -> DaprCredentialVault:
        vault = DaprCredentialVault(MagicMock())
        vault._get_secret = get_secret  # type: ignore[method-assign]
        return vault

    async def test_probes_run_concurrently_not_serially(self) -> None:
        """N slow probes must cost ~one probe, not N.

        Asserted via observed overlap rather than wall-clock, so it can't flake
        on a loaded runner. Against the pre-fix serial implementation the gate
        is never set and this deadlocks into the wait_for timeout.
        """
        import asyncio

        state = {"in_flight": 0, "peak": 0}
        gate = asyncio.Event()

        async def _get_secret(value: str, *, log_label: str | None = None):
            state["in_flight"] += 1
            state["peak"] = max(state["peak"], state["in_flight"])
            if state["in_flight"] >= 3:
                gate.set()
            await gate.wait()
            state["in_flight"] -= 1
            return {}

        config = {"username": "u-lit", "password": "p-lit", "database": "db-lit"}

        await asyncio.wait_for(
            self._vault(_get_secret)._fetch_single_key_secrets(config), timeout=5
        )

        assert state["peak"] == 3, (
            "vault probes did not overlap — still serial, which is the "
            "regression this test exists to catch"
        )

    async def test_concurrency_is_bounded(self) -> None:
        """Fan-out is capped so a wide config can't burst a vault into
        throttling."""
        import asyncio

        from application_sdk.infrastructure._single_key_probe import (
            MAX_CONCURRENT_SINGLE_KEY_PROBES as CAP,
        )

        state = {"in_flight": 0, "peak": 0}
        wave_full = asyncio.Event()

        async def _get_secret(value: str, *, log_label: str | None = None):
            state["in_flight"] += 1
            state["peak"] = max(state["peak"], state["in_flight"])
            if state["in_flight"] >= CAP:
                wave_full.set()
            await wave_full.wait()
            state["in_flight"] -= 1
            return {}

        config = {f"f{i}": f"lit-{i}" for i in range(CAP * 2)}

        await asyncio.wait_for(
            self._vault(_get_secret)._fetch_single_key_secrets(config), timeout=5
        )

        assert state["peak"] == CAP

    async def test_inner_key_collision_resolves_in_candidate_order(self) -> None:
        """The load-bearing ordering guarantee.

        Each probe's *inner* keys are merged into one dict, so two probes
        returning the same inner key are last-writer-wins. Serial iteration
        order was the tiebreak; concurrent completion order must not become it,
        or the resolved credential changes under load.

        Here the *second* candidate wins, and it is deliberately made to
        resolve *first* so completion order and candidate order disagree.
        """
        import asyncio

        async def _get_secret(value: str, *, log_label: str | None = None):
            if value == "ref-two":
                # Wins on candidate order, resolves first.
                return {"password": "from-two"}
            await asyncio.sleep(0.01)
            return {"password": "from-one"}

        config = {"a": "ref-one", "b": "ref-two"}

        collected = await self._vault(_get_secret)._fetch_single_key_secrets(config)

        assert collected == {"password": "from-two"}, (
            "inner-key collision resolved by completion order instead of "
            "candidate order — resolved credentials would vary under load"
        )

    async def test_each_unique_ref_key_probed_exactly_once(self) -> None:
        """De-duplication must hold under concurrency."""
        calls: list[str] = []

        async def _get_secret(value: str, *, log_label: str | None = None):
            calls.append(value)
            return {}

        config = {
            "username": "shared-key",
            "password": "shared-key",
            "extra": {"role": "shared-key", "warehouse": "other-key"},
        }

        await self._vault(_get_secret)._fetch_single_key_secrets(config)

        assert sorted(calls) == ["other-key", "shared-key"]

    async def test_cold_start_outage_propagates_even_when_others_resolve(self) -> None:
        """A probe that never got an answer must surface as an outage rather
        than being masked by its siblings' success, hash-labelled."""
        from application_sdk.infrastructure.secrets import SecretStoreUnavailableError

        async def _get_secret(value: str, *, log_label: str | None = None):
            if value == "unreachable-key":
                raise SecretStoreUnavailableError(value)
            return {"password": "fine"}

        config = {"a": "unreachable-key", "b": "fine-key"}

        with pytest.raises(SecretStoreUnavailableError) as exc_info:
            await self._vault(_get_secret)._fetch_single_key_secrets(config)

        assert "unreachable-key" not in str(exc_info.value)
        assert "sha256:" in str(exc_info.value)

    async def test_terminal_outage_surfaces_as_unreachable_with_diagnostics(
        self,
    ) -> None:
        """A budget-exhausted DaprSidecarUnreachableError must surface as the
        TERMINAL SecretStoreUnreachableError — redacted, carrying the secret-free
        component/attempts/elapsed diagnostics — not the transient sibling."""
        from application_sdk.errors.leaves import DaprSidecarUnreachableError
        from application_sdk.infrastructure.secrets import (
            SecretStoreUnavailableError,
            SecretStoreUnreachableError,
        )

        async def _get_secret(value: str, *, log_label: str | None = None):
            raise DaprSidecarUnreachableError(
                message="Dapr sidecar unreachable: component=secretstore "
                "after 2 attempts over 120.0s",
                component="secretstore",
                attempts=2,
                elapsed_seconds=120.0,
            )

        config = {"a": "unreachable-key"}

        with pytest.raises(SecretStoreUnreachableError) as exc_info:
            await self._vault(_get_secret)._fetch_single_key_secrets(config)

        err = exc_info.value
        assert isinstance(err, ColdStartRaceError)
        assert not isinstance(err, SecretStoreUnavailableError)
        assert err.component == "secretstore"
        assert err.attempts == 2
        assert err.elapsed_seconds == 120.0
        assert "unreachable-key" not in str(err)
        assert "sha256:" in str(err)
        assert err.cause is None

    async def test_throttle_on_one_field_keeps_the_value(self) -> None:
        """FND-4407 bridge, SDK <= 3.49 behaviour: a throttle is a store
        answer, so the field is kept and the resolved field still merges."""
        from application_sdk.infrastructure.secrets import SecretStoreTransientError

        async def _get_secret(value: str, *, log_label: str | None = None):
            if value == "real-key":
                return {"password": "resolved"}
            raise SecretStoreTransientError(
                "ThrottlingException", secret_name=value, retryable=True
            )

        config = {"a": "real-key", "b": "throttled-key"}

        result = await self._vault(_get_secret)._fetch_single_key_secrets(config)

        assert result == {"password": "resolved"}

    async def test_refusal_on_one_field_keeps_the_value(self) -> None:
        """FND-4407 bridge on the SDR vault path. Single-key mode only runs
        for agent-sourced configs, whose store is the customer's SDR store,
        so a refused plain value is kept, exactly as on the agent_json path."""
        from application_sdk.infrastructure.secrets import SecretStoreError

        async def _get_secret(value: str, *, log_label: str | None = None):
            if value == "real-key":
                return {"password": "resolved"}
            raise SecretStoreError("AccessDenied", secret_name=value, retryable=True)

        config = {"a": "real-key", "b": "plain-value"}

        secrets = await self._vault(_get_secret)._fetch_single_key_secrets(config)

        assert secrets == {"password": "resolved"}


def test_outage_types_stay_importable_from_this_module() -> None:
    """These shipped as importable names of ``credential_vault``; dropping the
    re-export would turn an app's import into ``ImportError``
    (docs/standards/symbols.md)."""
    from application_sdk.errors.leaves import DaprSidecarUnreachableError
    from application_sdk.infrastructure._dapr import credential_vault
    from application_sdk.infrastructure.secrets import (
        SecretStoreUnavailableError,
        SecretStoreUnreachableError,
    )

    assert credential_vault.DaprSidecarUnreachableError is DaprSidecarUnreachableError
    assert credential_vault.SecretStoreUnavailableError is SecretStoreUnavailableError
    assert credential_vault.SecretStoreUnreachableError is SecretStoreUnreachableError


class TestDaprCredentialVaultMissingConfigBlob:
    """Some object-store bindings (Azure Blob among them) answer a GET for a
    key that does not exist with HTTP 500 and a "not found" Dapr error body,
    not a 200 with empty data. That is a missing credential config. It gets
    a short re-read ladder of its own (a not-found can be transient) and then
    fails with the real cause, rather than being retried for the whole
    cold-start budget and reported as an unreachable sidecar."""

    def _make_vault(self, mock_client: MagicMock) -> DaprCredentialVault:
        return DaprCredentialVault(
            mock_client,
            upstream_binding_name="upstream-objectstore",
            secret_store_name="secretstore",
        )

    @pytest.mark.parametrize(
        "dapr_message",
        [
            "error invoking output binding upstream-objectstore: blob not found",
            "error invoking output binding upstream-objectstore: "
            "BlobNotFound: The specified blob does not exist.",
            "error invoking output binding upstream-objectstore: "
            "NoSuchKey: The specified key does not exist.",
            # The AWS S3 binding maps NoSuchKey to this text before it
            # reaches the sidecar's error body.
            "error invoking output binding upstream-objectstore: object not found",
            # Older daprd GCP bucket bindings wrap the Go client's
            # storage.ErrObjectNotExist instead of mapping the 404.
            "error invoking output binding upstream-objectstore: gcp bucketgcp "
            "bucket binding error while downloading object: storage: object "
            "doesn't exist",
            # Raw GCS JSON API 404 text.
            "error invoking output binding upstream-objectstore: googleapi: "
            "Error 404: No such object: example-bucket/example-key, notFound",
        ],
    )
    async def test_missing_credential_config_blob_is_not_retried_as_cold_start(
        self, deterministic_dapr_cold_start_deadline, dapr_message: str
    ) -> None:
        mock_client = MagicMock()
        mock_client.invoke_binding = AsyncMock(side_effect=_binding_500(dapr_message))

        with (
            patch("application_sdk.constants.DEPLOYMENT_NAME", "production"),
            _vault_sleep() as sleep,
        ):
            vault = self._make_vault(mock_client)
            with pytest.raises(CredentialVaultError) as exc_info:
                await vault.get_credentials("example-credential")

        assert "No credential config found" in str(exc_info.value)
        # One read per ladder step, each answered at once: no cold-start retry.
        assert mock_client.invoke_binding.await_count == 4
        # Three re-reads, each within the SPREAD bounds of its step.
        delays = [c.args[0] for c in sleep.await_args_list]
        assert len(delays) == 3
        for delay, step in zip(delays, (2.0, 5.0, 10.0), strict=True):
            assert 0.5 * step <= delay <= 1.5 * step

    @pytest.mark.parametrize(
        "dapr_message",
        [
            # A missing bucket or container is a misconfigured binding, not a
            # missing credential: it must not be reported as "no config".
            "gcp bucketgcp bucket binding error while downloading object: "
            "storage: bucket doesn't exist",
            "error downloading az blob: ContainerNotFound: The specified "
            "container does not exist.",
            "s3 binding error: error downloading S3 object: NoSuchBucket",
        ],
    )
    def test_missing_bucket_is_not_a_missing_object(self, dapr_message: str) -> None:
        from application_sdk.infrastructure._dapr import credential_vault

        assert credential_vault._MISSING_OBJECT_RE.search(dapr_message) is None

    async def test_missing_config_ladder_is_jittered_through_backoff(
        self, deterministic_dapr_cold_start_deadline
    ) -> None:
        """Workers that all hit the same restarting gateway must not re-read in
        lockstep at +2, +7 and +17 s: each delay is the step scaled by the
        shared Backoff's SPREAD draw, not the literal step."""
        mock_client = MagicMock()
        mock_client.invoke_binding = AsyncMock(
            side_effect=_binding_500("error invoking output binding: object not found")
        )
        # retry_async also draws a delay for the give-up attempt, which it
        # never sleeps on; the fourth draw covers that.
        draws = [0.6, 1.4, 0.9, 1.0]

        with (
            patch("application_sdk.constants.DEPLOYMENT_NAME", "production"),
            _vault_sleep() as sleep,
            patch("application_sdk.common.backoff.random") as fake_random,
        ):
            fake_random.uniform.side_effect = draws
            vault = self._make_vault(mock_client)
            with pytest.raises(CredentialConfigNotFoundError):
                await vault.get_credentials("example-credential")

        delays = [c.args[0] for c in sleep.await_args_list]
        assert delays == pytest.approx([2.0 * 0.6, 5.0 * 1.4, 10.0 * 0.9])
        assert delays != [2.0, 5.0, 10.0]
        assert {c.args for c in fake_random.uniform.call_args_list} == {(0.5, 1.5)}

    async def test_missing_config_that_appears_within_the_ladder_resolves(
        self, deterministic_dapr_cold_start_deadline
    ) -> None:
        from application_sdk.infrastructure._dapr.http import BindingResult

        config = {"credentialSource": "direct", "host": "db.example.com"}
        mock_client = _make_mock_dapr_client(config_bytes=b"{}", secret_data={})
        mock_client.invoke_binding = AsyncMock(
            side_effect=[
                _binding_500("error invoking output binding: object not found"),
                _binding_500("error invoking output binding: object not found"),
                BindingResult(data=msgspec.json.encode(config), metadata={}),
            ]
        )

        with (
            patch("application_sdk.constants.DEPLOYMENT_NAME", "production"),
            _vault_sleep(),
        ):
            vault = self._make_vault(mock_client)
            result = await vault.get_credentials("example-credential")

        assert result["host"] == "db.example.com"
        assert mock_client.invoke_binding.await_count == 3

    async def test_missing_config_for_the_whole_ladder_reports_attempts(
        self, deterministic_dapr_cold_start_deadline
    ) -> None:
        mock_client = MagicMock()
        mock_client.invoke_binding = AsyncMock(
            side_effect=_binding_500("error invoking output binding: object not found")
        )

        with (
            patch("application_sdk.constants.DEPLOYMENT_NAME", "production"),
            _vault_sleep(),
        ):
            vault = self._make_vault(mock_client)
            with pytest.raises(CredentialVaultError) as exc_info:
                await vault.get_credentials("example-credential")

        message = str(exc_info.value)
        assert "No credential config found for GUID example-credential" in message
        assert "not-found on 4 attempts over 17s" in message
        assert isinstance(exc_info.value, CredentialConfigNotFoundError)
        # Code-keyed consumers must see the same code as before the subtype.
        assert exc_info.value.code == CredentialVaultError.code

    async def test_empty_config_reply_is_not_reported_as_confirmed_absence(
        self, deterministic_dapr_cold_start_deadline
    ) -> None:
        """A successful but empty reply is not the store saying "not found"."""
        from application_sdk.infrastructure._dapr.http import BindingResult

        mock_client = MagicMock()
        mock_client.invoke_binding = AsyncMock(
            side_effect=[
                _binding_500("error invoking output binding: object not found"),
                BindingResult(data=b"", metadata={}),
                _binding_500("error invoking output binding: object not found"),
                _binding_500("error invoking output binding: object not found"),
            ]
        )

        with (
            patch("application_sdk.constants.DEPLOYMENT_NAME", "production"),
            _vault_sleep(),
        ):
            vault = self._make_vault(mock_client)
            with pytest.raises(CredentialVaultError) as exc_info:
                await vault.get_credentials("example-credential")

        assert not isinstance(exc_info.value, CredentialConfigNotFoundError)
        assert "empty reply within 4 attempts" in str(exc_info.value)

    async def test_binding_500_without_not_found_is_still_retried(
        self, deterministic_dapr_cold_start_deadline
    ) -> None:
        mock_client = MagicMock()
        mock_client.invoke_binding = AsyncMock(
            side_effect=_binding_500(
                "error invoking output binding: context deadline exceeded"
            )
        )

        with patch("application_sdk.constants.DEPLOYMENT_NAME", "production"):
            vault = self._make_vault(mock_client)
            with pytest.raises(CredentialVaultError) as exc_info:
                await vault.get_credentials("example-credential")

        assert "No credential config found" not in str(exc_info.value)
        assert mock_client.invoke_binding.await_count > 1

    async def test_connection_refused_on_config_fetch_is_still_retried(
        self, deterministic_dapr_cold_start_deadline
    ) -> None:
        mock_client = MagicMock()
        mock_client.invoke_binding = AsyncMock(
            side_effect=httpx.ConnectError("all connection attempts failed")
        )

        with patch("application_sdk.constants.DEPLOYMENT_NAME", "production"):
            vault = self._make_vault(mock_client)
            with pytest.raises(CredentialVaultError) as exc_info:
                await vault.get_credentials("example-credential")

        assert "No credential config found" not in str(exc_info.value)
        assert mock_client.invoke_binding.await_count > 1
