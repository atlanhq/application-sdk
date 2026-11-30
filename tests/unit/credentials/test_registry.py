"""Unit tests for CredentialTypeRegistry."""

import pytest

from application_sdk.credentials.errors import CredentialParseError
from application_sdk.credentials.registry import CredentialTypeRegistry, get_registry
from application_sdk.credentials.types import (
    ApiKeyCredential,
    BasicCredential,
    BearerTokenCredential,
    CertificateCredential,
    Credential,
    OAuthClientCredential,
)


@pytest.fixture
def registry():
    """Return a fresh registry for each test (reset the singleton)."""
    reg = CredentialTypeRegistry()
    # Reset internal state to ensure builtins are re-registered cleanly
    reg._registry = {}
    reg._initialized = False
    return reg


class TestBuiltinRegistration:
    def test_all_builtins_registered(self, registry):
        types = registry.registered_types()
        expected = [
            "api_key",
            "atlan_api_token",
            "atlan_oauth_client",
            "basic",
            "bearer_token",
            "certificate",
            "git_ssh",
            "git_token",
            "oauth_client",
        ]
        for t in expected:
            assert t in types, f"Expected '{t}' to be registered"

    def test_parse_basic(self, registry):
        cred = registry.parse("basic", {"username": "user", "password": "pass"})
        assert isinstance(cred, BasicCredential)
        assert cred.username == "user"

    def test_parse_api_key(self, registry):
        cred = registry.parse("api_key", {"api_key": "secret"})
        assert isinstance(cred, ApiKeyCredential)
        assert cred.api_key == "secret"

    def test_parse_bearer_token(self, registry):
        cred = registry.parse("bearer_token", {"token": "tok"})
        assert isinstance(cred, BearerTokenCredential)

    def test_parse_oauth_client(self, registry):
        cred = registry.parse(
            "oauth_client",
            {
                "client_id": "cid",
                "client_secret": "csec",
                "token_url": "https://auth.example.com/token",
            },
        )
        assert isinstance(cred, OAuthClientCredential)

    def test_parse_certificate(self, registry):
        cred = registry.parse("certificate", {"key_data": "pem-key"})
        assert isinstance(cred, CertificateCredential)


#: One valid stored payload per built-in type. A new built-in type must add an
#: entry, or ``test_every_builtin_has_a_sample`` fails.
_VALID_PAYLOADS: dict[str, dict[str, object]] = {
    "api_key": {"api_key": "k"},
    "atlan_api_token": {"token": "t", "base_url": "https://t.atlan.com"},
    "atlan_oauth_client": {"client_id": "c", "client_secret": "s", "access_token": "a"},
    "basic": {"username": "u", "password": "p"},
    "bearer_token": {"token": "t"},
    "certificate": {"cert_data": "pem"},
    "git_ssh": {"key_data": "pem"},
    "git_token": {"token": "t"},
    "oauth_client": {
        "client_id": "c",
        "client_secret": "s",
        "token_url": "https://auth.example.com/token",
        "access_token": "a",
    },
}


class TestEveryBuiltinType:
    def test_every_builtin_has_a_sample(self, registry):
        assert set(_VALID_PAYLOADS) == set(registry.registered_types())

    @pytest.mark.parametrize("type_name", sorted(_VALID_PAYLOADS))
    def test_exposes_auth_headers(self, registry, type_name):
        cred = registry.parse(type_name, _VALID_PAYLOADS[type_name])
        assert isinstance(cred, Credential)
        assert type(cred) is registry.get_class(type_name)
        headers = cred.auth_headers()
        assert isinstance(headers, dict)
        assert all(
            isinstance(k, str) and isinstance(v, str) for k, v in headers.items()
        )

    @pytest.mark.parametrize("type_name", sorted(_VALID_PAYLOADS))
    def test_empty_payload_raises_parse_error(self, registry, type_name):
        with pytest.raises(CredentialParseError, match=type_name):
            registry.parse(type_name, {})


class TestParseFailures:
    def test_misnamed_keys_raise(self, registry):
        """A secret stored under the wrong keys fails at parse, not as a 401 later."""
        with pytest.raises(CredentialParseError, match="password: Field required"):
            registry.parse("basic", {"user": "a"})

    def test_garbage_expiry_raises(self, registry):
        with pytest.raises(CredentialParseError, match="expires_at"):
            registry.parse("bearer_token", {"token": "t", "expires_at": "soon"})

    def test_error_carries_no_input_values(self, registry):
        """The message names fields and reasons only, never the stored values,
        and the pydantic error (whose text can quote them) is not chained."""
        with pytest.raises(CredentialParseError) as exc:
            registry.parse("basic", {"username": "", "password": "hunter2"})
        assert "hunter2" not in str(exc.value)
        assert exc.value.__cause__ is None

    def test_custom_type_without_hidden_input_does_not_leak(self, registry):
        from pydantic import BaseModel

        class Leaky(BaseModel):
            token: int

        registry.register_credential_type(
            "leaky", Leaky, lambda data: Leaky.model_validate(data)
        )
        with pytest.raises(CredentialParseError, match="token") as exc:
            registry.parse("leaky", {"token": "hunter2"})
        assert "hunter2" not in str(exc.value)


class TestCustomRegistration:
    def test_register_custom_type(self, registry):
        import dataclasses

        @dataclasses.dataclass(frozen=True)
        class MyCredential:
            token: str

            @property
            def credential_type(self) -> str:
                return "my_custom"

            async def validate(self) -> None:
                pass

            def auth_headers(self) -> dict[str, str]:
                return {"Authorization": f"Bearer {self.token}"}

        def _parse_my(data):
            return MyCredential(token=data.get("token", ""))

        registry.register_credential_type("my_custom", MyCredential, _parse_my)
        cred = registry.parse("my_custom", {"token": "abc"})
        assert isinstance(cred, MyCredential)
        assert cred.token == "abc"

    def test_unknown_type_raises(self, registry):
        with pytest.raises(CredentialParseError, match="No parser registered"):
            registry.parse("nonexistent_type", {})

    def test_get_class(self, registry):
        cls = registry.get_class("basic")
        assert cls is BasicCredential

    def test_get_class_unknown(self, registry):
        assert registry.get_class("nonexistent") is None


class TestSingleton:
    def test_singleton_identity(self):
        a = get_registry()
        b = get_registry()
        assert a is b
