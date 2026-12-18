"""Unit tests for CredentialResolver."""

from unittest.mock import AsyncMock

import httpx
import msgspec
import pytest

from application_sdk.credentials.errors import (
    CredentialNotFoundError,
    CredentialParseError,
)
from application_sdk.credentials.ref import (
    CredentialRef,
    _guid_credential_ref,
    api_key_ref,
    basic_ref,
)
from application_sdk.credentials.resolver import CredentialResolver
from application_sdk.credentials.types import (
    ApiKeyCredential,
    BasicCredential,
    RawCredential,
)
from application_sdk.errors import AppError, DependencyUnavailableError
from application_sdk.errors.leaves import InvalidInputError
from application_sdk.infrastructure.secrets import SecretStoreUnavailableError
from application_sdk.testing.mocks import MockSecretStore


@pytest.fixture
def store():
    return MockSecretStore()


@pytest.fixture
def resolver(store):
    return CredentialResolver(store)


class TestNewPath:
    """Tests for the new (non-legacy) resolution path."""

    async def test_resolve_api_key(self, store, resolver):
        store.set(
            "prod-key",
            msgspec.json.encode({"type": "api_key", "api_key": "secret123"}).decode(),
        )
        ref = api_key_ref("prod-key")
        cred = await resolver.resolve(ref)
        assert isinstance(cred, ApiKeyCredential)
        assert cred.api_key == "secret123"

    async def test_resolve_basic(self, store, resolver):
        store.set(
            "db-creds",
            msgspec.json.encode(
                {"type": "basic", "username": "u", "password": "p"}
            ).decode(),
        )
        ref = basic_ref("db-creds")
        cred = await resolver.resolve(ref)
        assert isinstance(cred, BasicCredential)
        assert cred.username == "u"

    async def test_type_from_data_overrides_ref_type(self, store, resolver):
        """'type' field in JSON takes precedence over ref.credential_type."""
        store.set(
            "cred", msgspec.json.encode({"type": "api_key", "api_key": "k"}).decode()
        )
        # Ref says basic, but data says api_key
        ref = CredentialRef(name="cred", credential_type="basic")
        cred = await resolver.resolve(ref)
        assert isinstance(cred, ApiKeyCredential)

    async def test_not_found_raises(self, resolver):
        ref = api_key_ref("nonexistent")
        with pytest.raises(CredentialNotFoundError):
            await resolver.resolve(ref)

    async def test_invalid_json_raises(self, store, resolver):
        store.set("bad", "not-json")
        ref = api_key_ref("bad")
        with pytest.raises(CredentialParseError):
            await resolver.resolve(ref)

    async def test_unknown_type_raises(self, store, resolver):
        store.set("cred", msgspec.json.encode({"type": "unknown_type_xyz"}).decode())
        ref = CredentialRef(name="cred", credential_type="unknown_type_xyz")
        with pytest.raises(CredentialParseError, match="No parser registered"):
            await resolver.resolve(ref)

    async def test_resolve_raw_returns_dict(self, store, resolver):
        data = {"type": "api_key", "api_key": "secret"}
        store.set("my-key", msgspec.json.encode(data).decode())
        ref = api_key_ref("my-key")
        raw = await resolver.resolve_raw(ref)
        assert isinstance(raw, dict)
        assert raw["api_key"] == "secret"


class TestNamedPathColdStartRetry:
    """The named-path fetch (``_fetch_raw_json``) races the same cold Dapr
    sidecar the agent bundle fetch does, and shares its retry engine."""

    async def test_retries_transient_failure_then_succeeds(
        self, fast_dapr_cold_start_retry
    ) -> None:
        calls = {"n": 0}

        class ColdThenReady:
            async def get(self, name: str) -> str:
                calls["n"] += 1
                if calls["n"] < 3:  # sidecar still cold on the first two tries
                    raise SecretStoreUnavailableError(name)
                return msgspec.json.encode(
                    {"type": "api_key", "api_key": "secret123"}
                ).decode()

        resolver = CredentialResolver(ColdThenReady())  # type: ignore[arg-type]

        cred = await resolver.resolve(api_key_ref("prod-key"))

        assert isinstance(cred, ApiKeyCredential)
        assert cred.api_key == "secret123"
        assert calls["n"] == 3  # rode out the two cold failures

    async def test_persistent_transient_failure_wraps_in_credential_error(
        self, deterministic_dapr_cold_start_deadline
    ) -> None:
        from application_sdk.credentials.errors import CredentialError

        # Also asserts the call count, so this test can't pass merely
        # because _fetch_raw_json wraps any exception into CredentialError —
        # it must actually have retried first.
        calls = {"n": 0}

        class AlwaysDown:
            async def get(self, name: str) -> str:
                calls["n"] += 1
                raise SecretStoreUnavailableError(name)

        resolver = CredentialResolver(AlwaysDown())  # type: ignore[arg-type]

        with pytest.raises(CredentialError):
            await resolver.resolve(api_key_ref("prod-key"))
        assert calls["n"] == 2


def _make_vault_patches(vault_return=None, vault_side_effect=None):
    """Build mock DaprCredentialVault + DaprClient patches for resolver tests.

    DaprCredentialVault and AsyncDaprClient are lazy-imported inside
    _resolve_by_guid from the ``application_sdk.infrastructure`` package, so
    they are patched there. Patching ``_dapr.http.AsyncDaprClient`` instead
    leaks: the package's lazy ``__getattr__`` caches whatever it resolves in
    its own globals, and the patch's teardown restores only the source module.
    """
    from unittest.mock import MagicMock, patch

    mock_vault = MagicMock()
    if vault_side_effect is not None:
        mock_vault.get_credentials = AsyncMock(side_effect=vault_side_effect)
    else:
        mock_vault.get_credentials = AsyncMock(return_value=vault_return or {})

    p_vault = patch(
        "application_sdk.infrastructure.DaprCredentialVault",
        MagicMock(return_value=mock_vault),
    )
    mock_dapr_instance = MagicMock()
    mock_dapr_instance.close = AsyncMock()
    p_dapr = patch(
        "application_sdk.infrastructure.AsyncDaprClient",
        MagicMock(return_value=mock_dapr_instance),
    )
    return p_vault, p_dapr, mock_vault


class TestGuidResolutionPath:
    """Tests for the GUID-based resolution path.

    The resolver always goes to DaprCredentialVault.get_credentials() for
    GUID-based credential resolution.
    """

    async def test_guid_resolution_uses_vault(self, store, resolver):
        """GUID resolution always goes to DaprCredentialVault."""
        p_vault, p_dapr, mock_vault = _make_vault_patches(
            vault_return={"host": "vault.example.com", "port": 5432}
        )
        with p_vault, p_dapr:
            ref = _guid_credential_ref("guid-abc")
            raw = await resolver.resolve_raw(ref)

        assert raw["host"] == "vault.example.com"
        assert raw["port"] == 5432
        mock_vault.get_credentials.assert_called_once_with("guid-abc")

    async def test_get_credentials_receives_string_not_dict(self, store, resolver):
        """Regression: resolver must pass the GUID as a plain string, not a dict."""
        from unittest.mock import MagicMock, patch

        captured: list = []
        expected_creds = {"host": "db.example.com", "port": 1025}

        async def _capture(guid):
            captured.append(guid)
            return expected_creds

        mock_vault = MagicMock()
        mock_vault.get_credentials = _capture
        mock_dapr = MagicMock()
        mock_dapr.close = AsyncMock()

        with (
            patch(
                "application_sdk.infrastructure.DaprCredentialVault",
                MagicMock(return_value=mock_vault),
            ),
            patch(
                "application_sdk.infrastructure.AsyncDaprClient",
                MagicMock(return_value=mock_dapr),
            ),
        ):
            ref = _guid_credential_ref("abc-123")
            raw = await resolver.resolve_raw(ref)

        assert captured == ["abc-123"], f"Expected string guid, got: {captured}"
        assert raw["host"] == "db.example.com"

    async def test_resolve_returns_typed_credential_for_known_type(
        self, store, resolver
    ):
        """Vault returns dict → resolver parses into typed credential."""
        p_vault, p_dapr, _ = _make_vault_patches(
            vault_return={"api_key": "secret-from-vault"}
        )
        with p_vault, p_dapr:
            ref = _guid_credential_ref("abc-123", credential_type="api_key")
            cred = await resolver.resolve(ref)

        assert isinstance(cred, ApiKeyCredential)
        assert cred.api_key == "secret-from-vault"

    async def test_resolve_unknown_type_returns_raw_credential(self, store, resolver):
        """Vault returns dict, unknown type → resolver wraps in RawCredential."""
        p_vault, p_dapr, _ = _make_vault_patches(
            vault_return={"host": "db.example.com", "username": "u"}
        )
        with p_vault, p_dapr:
            ref = _guid_credential_ref("abc-123")
            cred = await resolver.resolve(ref)

        assert isinstance(cred, RawCredential)
        assert cred.get("host") == "db.example.com"

    @pytest.mark.parametrize("method", ["resolve_raw", "resolve"])
    async def test_vault_error_raises_credential_not_found(
        self, store, resolver, method
    ):
        """When the GUID is absent from the local store AND DaprCredentialVault
        raises, the resolver re-raises as CredentialNotFoundError.

        Tests both resolve_raw() and resolve() paths.
        """
        p_vault, p_dapr, _ = _make_vault_patches(
            vault_side_effect=RuntimeError("Dapr state store unavailable")
        )
        with p_vault, p_dapr:
            ref = _guid_credential_ref("abc-123")
            with pytest.raises(CredentialNotFoundError):
                await getattr(resolver, method)(ref)

    @pytest.mark.parametrize("method", ["resolve_raw", "resolve"])
    async def test_vault_dependency_unavailable_is_not_collapsed_to_not_found(
        self, store, resolver, method
    ):
        """A genuine dependency-unavailable failure from the vault (e.g. a
        cold-start retry that exhausted its budget) must propagate as-is,
        not collapse into CredentialNotFoundError — that would misreport a
        retryable platform outage as a non-retryable, user-facing
        "credential not found".

        Mirrors how DaprCredentialVault.get_credentials() actually produces
        this: its catch-all wraps the surviving ColdStartRaceError (e.g.
        SecretStoreUnavailableError, from an exhausted retry_past_dapr_cold_start
        budget) as `cause` on a generic CredentialVaultUnavailableError — the resolver
        must key off that `cause`, not just the CredentialVaultUnavailableError type
        itself (see the sibling "genuinely missing config" test below).
        """
        from application_sdk.infrastructure.credential_vault import (
            CredentialVaultUnavailableError,
        )
        from application_sdk.infrastructure.secrets import SecretStoreUnavailableError

        p_vault, p_dapr, _ = _make_vault_patches(
            vault_side_effect=CredentialVaultUnavailableError(
                message="Failed to resolve credentials for abc-123: secret store unavailable",
                credential_guid="abc-123",
                cause=SecretStoreUnavailableError("abc-123"),
            )
        )
        with p_vault, p_dapr:
            ref = _guid_credential_ref("abc-123")
            with pytest.raises(CredentialVaultUnavailableError):
                await getattr(resolver, method)(ref)

    @pytest.mark.parametrize("method", ["resolve_raw", "resolve"])
    async def test_vault_genuinely_missing_config_collapses_to_not_found(
        self, store, resolver, method
    ):
        """A CredentialVaultUnavailableError raised directly for a genuinely-absent
        credential config (no `cause` — e.g. DaprCredentialVault's
        "No credential config found for GUID ..." case) must still collapse
        to CredentialNotFoundError, exactly like any other definitive
        failure from the vault. This must NOT be swept up by the
        DependencyUnavailableError guard just because the deprecated
        CredentialVaultUnavailableError umbrella type happens to subclass it.
        """
        from application_sdk.infrastructure.credential_vault import (
            CredentialVaultUnavailableError,
        )

        p_vault, p_dapr, _ = _make_vault_patches(
            vault_side_effect=CredentialVaultUnavailableError(
                message="No credential config found for GUID abc-123 in upstream store",
                credential_guid="abc-123",
            )
        )
        with p_vault, p_dapr:
            ref = _guid_credential_ref("abc-123")
            with pytest.raises(CredentialNotFoundError):
                await getattr(resolver, method)(ref)

    @pytest.mark.parametrize("method", ["resolve_raw", "resolve"])
    async def test_bare_dependency_unavailable_propagates(
        self, store, resolver, method
    ):
        """A vault that raises DependencyUnavailableError directly (not the
        CredentialVaultUnavailableError wrapper) is a platform outage: it must
        propagate as-is, not become a user-facing CredentialNotFoundError.
        """
        outage = DependencyUnavailableError(
            message="vault unreachable", service="credential-vault"
        )
        p_vault, p_dapr, _ = _make_vault_patches(vault_side_effect=outage)
        with p_vault, p_dapr:
            ref = _guid_credential_ref("abc-123")
            with pytest.raises(DependencyUnavailableError) as ei:
                await getattr(resolver, method)(ref)

        assert ei.value is outage
        assert not isinstance(ei.value, CredentialNotFoundError)

    @pytest.mark.parametrize(
        "vault_kwargs",
        [
            {"vault_return": {"host": "db.example.com"}},
            {"vault_side_effect": RuntimeError("vault down")},
        ],
        ids=["success", "failure"],
    )
    async def test_dapr_client_closed_on_success_and_failure(
        self, store, resolver, vault_kwargs
    ):
        """The per-resolve Dapr client is closed whether the vault answers or raises."""
        p_vault, p_dapr, _ = _make_vault_patches(**vault_kwargs)
        dapr_client = p_dapr.new.return_value
        with p_vault, p_dapr:
            ref = _guid_credential_ref("abc-123")
            try:
                await resolver.resolve_raw(ref)
            except CredentialNotFoundError:
                pass

        dapr_client.close.assert_awaited_once()


class TestAgentTypedSection:
    """An agent credential's typed section is what the registry parses."""

    async def test_typed_section_is_parsed_not_flat_dict(self, store, resolver):
        from unittest.mock import patch

        from application_sdk.credentials.spec import AgentCredentialSpec

        agent_data = {
            "auth-type": "basic",
            "username": "flat-user",
            "password": "flat-pass",
            "basic": {"username": "section-user", "password": "section-pass"},
        }
        spec = AgentCredentialSpec.model_validate(
            {"agent-name": "test-agent", "secret-path": "atlan/dev/x"}
        )
        with patch(
            "application_sdk.credentials.agent.resolve_agent_credential",
            AsyncMock(return_value=agent_data),
        ):
            cred = await resolver.resolve(CredentialRef(agent_spec=spec))

        assert isinstance(cred, BasicCredential)
        assert cred.username == "section-user"
        assert cred.password == "section-pass"


# ---------------------------------------------------------------------------
# End-to-end credential resolution test
# ---------------------------------------------------------------------------


class TestEndToEndCredentialResolution:
    """Integration test: write secrets locally + mock object store, verify merged result."""

    async def test_resolve_raw_merges_sensitive_and_nonsensitive(
        self, tmp_path, monkeypatch
    ):
        """Full flow: secrets.json (sensitive) + mock vault config (non-sensitive)
        → resolve_raw returns merged dict with all fields.
        """
        from unittest.mock import MagicMock, patch

        guid = "e2e-test-guid-abc123"

        # 1. Write sensitive secrets to local secrets.json
        secrets_dir = tmp_path / "local" / "dapr" / "secrets"
        secrets_dir.mkdir(parents=True)
        secrets_file = secrets_dir / "secrets.json"
        sensitive_data = {
            guid: {
                "username": "admin",
                "password": "s3cret",
                "extra": {"ssl_cert": "-----BEGIN CERT-----"},
            }
        }
        secrets_file.write_text(msgspec.json.encode(sensitive_data).decode())

        # 2. Set up mock DaprCredentialVault that reads local secrets
        #    and returns config merged with secrets (simulating local env)
        non_sensitive_config = {
            "credentialSource": "direct",
            "host": "db.example.com",
            "port": 5432,
            "authType": "basic",
        }

        from application_sdk.infrastructure._dapr.http import BindingResult

        mock_client = MagicMock()
        mock_client.invoke_binding = AsyncMock(
            return_value=BindingResult(
                data=msgspec.json.encode(non_sensitive_config), metadata={}
            )
        )
        mock_client.close = AsyncMock()

        # In local env, _get_secret reads from local file instead of Dapr
        monkeypatch.chdir(tmp_path)
        with (
            patch("application_sdk.constants.DEPLOYMENT_NAME", "local"),
            patch(
                "application_sdk.infrastructure._dapr.http.AsyncDaprClient",
                MagicMock(return_value=mock_client),
            ),
        ):
            from application_sdk.infrastructure._dapr.credential_vault import (
                DaprCredentialVault,
            )

            vault = DaprCredentialVault(
                mock_client,
                upstream_binding_name="upstream",
                secret_store_name="secretstore",
            )
            result = await vault.get_credentials(guid)

        # 3. Verify merged result has both sensitive and non-sensitive fields
        assert result["host"] == "db.example.com"
        assert result["port"] == 5432
        assert result["authType"] == "basic"
        assert result["username"] == "admin"
        assert result["password"] == "s3cret"
        assert result["extra"] == {"ssl_cert": "-----BEGIN CERT-----"}
        assert result["credentialSource"] == "direct"


# ---------------------------------------------------------------------------
# FND-6192: the classifier's verdict survives the vault and the resolver
# ---------------------------------------------------------------------------

_SECRET_KEY = "guid-abc"
_DAPR_PREFIX = (
    f"failed getting secret with key {_SECRET_KEY} from secret store secretstore: "
)


def _secret_500(backend_message: str) -> httpx.HTTPStatusError:
    """A Dapr secrets-API 500 with ``ERR_SECRET_GET`` and *backend_message*."""
    req = httpx.Request("GET", "http://localhost:3500/v1.0/secrets/secretstore/x")
    body = {"errorCode": "ERR_SECRET_GET", "message": _DAPR_PREFIX + backend_message}
    resp = httpx.Response(500, request=req, content=msgspec.json.encode(body))
    return httpx.HTTPStatusError("500", request=req, response=resp)


def _secret_4xx(status: int) -> httpx.HTTPStatusError:
    req = httpx.Request("GET", "http://localhost:3500/v1.0/secrets/secretstore/x")
    resp = httpx.Response(status, request=req)
    return httpx.HTTPStatusError(str(status), request=req, response=resp)


#: One raw Dapr failure per non-absent output of classify_secret_fetch_error.
_CLASSIFIER_CASES = {
    "access_denied": lambda: _secret_500(
        "AccessDeniedException: User is not authorized to perform "
        "secretsmanager:GetSecretValue"
    ),
    "throttle": lambda: _secret_500("ThrottlingException: Rate exceeded"),
    "unrecognised_store_failure": lambda: _secret_500("backend exploded"),
    "rejection_4xx": lambda: _secret_4xx(403),
    "unreachable": lambda: httpx.ConnectError("all connection attempts failed"),
}


class TestClassifierVerdictSurvivesGuidResolution:
    """Through the real DaprCredentialVault and CredentialResolver, the error a
    GUID resolution raises keeps the secret classifier's retryability and
    audience, instead of becoming a retryable vault outage (vault) or a
    non-retryable, user-facing "credential not found" (resolver).
    """

    @pytest.mark.parametrize("case", sorted(_CLASSIFIER_CASES))
    async def test_resolver_keeps_inner_retryability_and_audience(
        self, case, deterministic_dapr_cold_start_deadline
    ):
        from unittest.mock import MagicMock, patch

        from application_sdk.infrastructure._dapr.client import (
            classify_secret_fetch_error,
        )
        from application_sdk.infrastructure._dapr.http import BindingResult

        make_error = _CLASSIFIER_CASES[case]
        inner = classify_secret_fetch_error(_SECRET_KEY, make_error())

        dapr_client = MagicMock()
        dapr_client.invoke_binding = AsyncMock(
            return_value=BindingResult(
                data=msgspec.json.encode({"credentialSource": "direct"}),
                metadata={},
            )
        )
        dapr_client.get_secret = AsyncMock(side_effect=lambda **_: _raise(make_error()))
        dapr_client.close = AsyncMock()

        with (
            patch("application_sdk.constants.DEPLOYMENT_NAME", "production"),
            patch(
                "application_sdk.infrastructure.AsyncDaprClient",
                MagicMock(return_value=dapr_client),
            ),
        ):
            resolver = CredentialResolver(MockSecretStore())
            with pytest.raises(AppError) as exc_info:
                await resolver.resolve_raw(_guid_credential_ref(_SECRET_KEY))

        raised = exc_info.value
        assert not isinstance(raised, CredentialNotFoundError)
        assert raised.effective_retryable is inner.effective_retryable
        assert type(raised).audience is type(inner).audience
        assert type(raised).category is type(inner).category
        dapr_client.close.assert_awaited_once()

    async def test_access_denial_leaves_as_the_classifier_error(
        self, deterministic_dapr_cold_start_deadline
    ):
        """A denied fetch is not wrapped: its PERMISSION identity reaches the caller."""
        from unittest.mock import MagicMock, patch

        from application_sdk.infrastructure._dapr.http import BindingResult
        from application_sdk.infrastructure.secrets import (
            SecretStoreAccessDeniedError,
        )

        dapr_client = MagicMock()
        dapr_client.invoke_binding = AsyncMock(
            return_value=BindingResult(
                data=msgspec.json.encode({"credentialSource": "direct"}),
                metadata={},
            )
        )
        dapr_client.get_secret = AsyncMock(
            side_effect=_CLASSIFIER_CASES["access_denied"]()
        )
        dapr_client.close = AsyncMock()

        with (
            patch("application_sdk.constants.DEPLOYMENT_NAME", "production"),
            patch(
                "application_sdk.infrastructure.AsyncDaprClient",
                MagicMock(return_value=dapr_client),
            ),
        ):
            resolver = CredentialResolver(MockSecretStore())
            with pytest.raises(SecretStoreAccessDeniedError) as exc_info:
                await resolver.resolve_raw(_guid_credential_ref(_SECRET_KEY))

        assert exc_info.value.effective_retryable is False

    async def test_malformed_guid_is_non_retryable_invalid_input(self):
        from unittest.mock import MagicMock, patch

        dapr_client = MagicMock()
        dapr_client.invoke_binding = AsyncMock()
        dapr_client.close = AsyncMock()
        with patch(
            "application_sdk.infrastructure.AsyncDaprClient",
            MagicMock(return_value=dapr_client),
        ):
            resolver = CredentialResolver(MockSecretStore())
            with pytest.raises(InvalidInputError) as exc_info:
                await resolver.resolve_raw(_guid_credential_ref("../../etc/passwd"))

        assert exc_info.value.effective_retryable is False
        dapr_client.invoke_binding.assert_not_called()

    @pytest.mark.parametrize("cause_retryable", [True, False])
    async def test_wrapped_outage_propagates_only_when_retryable(
        self, store, resolver, cause_retryable
    ):
        """A CredentialVaultUnavailableError whose cause is a dependency outage
        propagates when that cause is retryable (any outage, not only a
        ColdStartRaceError), and collapses to not-found otherwise."""
        from application_sdk.infrastructure.credential_vault import (
            CredentialVaultUnavailableError,
        )
        from application_sdk.infrastructure.secrets import SecretStoreTransientError

        wrapper = CredentialVaultUnavailableError(
            message="Failed to resolve credentials for abc-123",
            credential_guid="abc-123",
            cause=SecretStoreTransientError(
                "throttled", secret_name="abc-123", retryable=cause_retryable
            ),
        )
        p_vault, p_dapr, _ = _make_vault_patches(vault_side_effect=wrapper)
        with p_vault, p_dapr:
            ref = _guid_credential_ref("abc-123")
            with pytest.raises(AppError) as exc_info:
                await resolver.resolve_raw(ref)

        if cause_retryable:
            assert exc_info.value is wrapper
        else:
            assert isinstance(exc_info.value, CredentialNotFoundError)


def _raise(exc: BaseException) -> None:
    raise exc


_BUNDLE_KEY = "example-tenant/db-bundle-path"


@pytest.mark.parametrize("case", sorted(set(_CLASSIFIER_CASES) - {"unreachable"}))
async def test_secret_key_absent_from_vault_error_text(case):
    """The secret key never reaches the error's ``str()`` or its serialized
    failure details: Dapr's message and httpx's URL both carry it."""
    from unittest.mock import MagicMock, patch

    from application_sdk.infrastructure._dapr.credential_vault import (
        DaprCredentialVault,
    )
    from application_sdk.infrastructure._dapr.http import BindingResult

    def _error() -> httpx.HTTPStatusError:
        exc = _CLASSIFIER_CASES[case]()
        message = msgspec.json.decode(exc.response.content or b"{}").get("message")
        req = httpx.Request(
            "GET", f"http://localhost:3500/v1.0/secrets/secretstore/{_BUNDLE_KEY}"
        )
        body = (
            {
                "errorCode": "ERR_SECRET_GET",
                "message": message.replace(_SECRET_KEY, _BUNDLE_KEY),
            }
            if message
            else None
        )
        content = msgspec.json.encode(body) if body else b""
        resp = httpx.Response(exc.response.status_code, request=req, content=content)
        return httpx.HTTPStatusError(f"error for {req.url}", request=req, response=resp)

    config = {"credentialSource": "agent", "secret-path": _BUNDLE_KEY}
    dapr_client = MagicMock()
    dapr_client.invoke_binding = AsyncMock(
        return_value=BindingResult(data=msgspec.json.encode(config), metadata={})
    )
    dapr_client.get_secret = AsyncMock(side_effect=lambda **_: _raise(_error()))

    with patch("application_sdk.constants.DEPLOYMENT_NAME", "production"):
        vault = DaprCredentialVault(
            dapr_client,
            upstream_binding_name="upstream",
            secret_store_name="secretstore",
        )
        with pytest.raises(AppError) as exc_info:
            await vault.get_credentials("guid-abc")

    raised = exc_info.value
    details = raised.to_failure_details()
    # ``secret_name`` is a structured field by design (evidence, and the
    # ``secret=`` part of ``str()``); the free text around it is not.
    own_str = str(raised).replace(f" | secret={_BUNDLE_KEY}", "")
    for text in (raised.message, own_str, details.message, details.cause_repr):
        assert _BUNDLE_KEY not in (text or "")


def test_unconfigured_store_cause_omits_the_request_url():
    """``ERR_SECRET_STORES_NOT_CONFIGURED`` keeps a cause whose text has no URL:
    the request path ends in the secret key, and the redactor does not mask
    URL paths."""
    from application_sdk.infrastructure._dapr.client import (
        classify_secret_fetch_error,
    )
    from application_sdk.infrastructure.secrets import SecretStoreUnavailableError

    req = httpx.Request(
        "GET", f"http://localhost:3500/v1.0/secrets/secretstore/{_BUNDLE_KEY}"
    )
    body = {"errorCode": "ERR_SECRET_STORES_NOT_CONFIGURED", "message": "none"}
    resp = httpx.Response(500, request=req, content=msgspec.json.encode(body))
    raw = httpx.HTTPStatusError(
        f"Server error for url '{req.url}'", request=req, response=resp
    )

    err = classify_secret_fetch_error(_BUNDLE_KEY, raw)

    assert isinstance(err, SecretStoreUnavailableError)
    assert isinstance(err.cause, httpx.HTTPStatusError)
    assert err.cause.response is resp
    assert _BUNDLE_KEY not in str(err.cause)
    assert _BUNDLE_KEY not in (err.to_failure_details().cause_repr or "")
