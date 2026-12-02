"""Unit tests for CredentialTypeRegistry."""

import pytest

from application_sdk.credentials.errors import CredentialParseError
from application_sdk.credentials.registry import CredentialTypeRegistry, get_registry
from application_sdk.credentials.types import (
    ApiKeyCredential,
    BasicCredential,
    BearerTokenCredential,
    CertificateCredential,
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


class TestParseErrors:
    def test_garbage_expiry_raises(self, registry):
        with pytest.raises(CredentialParseError, match="expires_at"):
            registry.parse("bearer_token", {"token": "t", "expires_at": "soon"})

    def test_scopes_string_is_split(self, registry):
        cred = registry.parse(
            "oauth_client",
            {"client_id": "c", "client_secret": "s", "token_url": "u", "scopes": "a b"},
        )
        assert cred.scopes == ("a", "b")

    def test_error_carries_no_input_values(self, registry):
        """The message names fields and reasons only, and the pydantic error
        (whose text can quote the stored values) is not chained."""
        with pytest.raises(CredentialParseError) as exc:
            registry.parse("bearer_token", {"token": "hunter2", "expires_at": "x"})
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

    def test_custom_validator_message_is_not_quoted(self, registry):
        """A custom validator's own text can quote the value it rejected."""
        from pydantic import BaseModel, field_validator

        class Echoing(BaseModel):
            token: str

            @field_validator("token")
            @classmethod
            def _check(cls, value: str) -> str:
                raise ValueError(f"bad token: {value}")

        registry.register_credential_type(
            "echoing", Echoing, lambda data: Echoing.model_validate(data)
        )
        with pytest.raises(CredentialParseError, match="token: value_error") as exc:
            registry.parse("echoing", {"token": "hunter2"})
        assert "hunter2" not in str(exc.value)

    def test_builtin_validator_message_is_kept(self, registry):
        """The SDK wrote the built-in types' messages, so they stay readable."""
        with pytest.raises(CredentialParseError, match="must be an ISO 8601 datetime"):
            registry.parse("bearer_token", {"token": "t", "expires_at": "soon"})

    def test_non_validation_error_is_named_by_type_only(self, registry):
        class Opaque:
            pass

        def _parse(data):
            raise KeyError(f"no field in {data!r}")

        registry.register_credential_type("opaque", Opaque, _parse)
        with pytest.raises(CredentialParseError, match="parser raised KeyError") as exc:
            registry.parse("opaque", {"token": "hunter2"})
        assert "hunter2" not in str(exc.value)
        assert exc.value.__cause__ is None
