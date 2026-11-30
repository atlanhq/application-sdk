"""Unit tests for built-in credential types."""

import base64
from datetime import UTC, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from application_sdk.credentials.errors import CredentialValidationError
from application_sdk.credentials.types import (
    ApiKeyCredential,
    BasicCredential,
    BearerTokenCredential,
    CertificateCredential,
    OAuthClientCredential,
    RawCredential,
)


class TestBasicCredential:
    def test_credential_type(self):
        cred = BasicCredential(username="user", password="pass")
        assert cred.credential_type == "basic"

    def test_auth_headers(self):
        cred = BasicCredential(username="user", password="pass")
        header = cred.auth_headers()["Authorization"]
        assert header.startswith("Basic ")
        assert base64.b64decode(header[6:]).decode() == "user:pass"

    def test_to_auth_header_is_deprecated_and_delegates(self):
        cred = BasicCredential(username="user", password="pass")
        with pytest.deprecated_call(match="auth_headers"):
            header = cred.to_auth_header()
        assert header == cred.auth_headers()["Authorization"]

    @pytest.mark.parametrize("field", ["username", "password"])
    def test_missing_field_raises(self, field):
        data = {"username": "user", "password": "pass"}
        del data[field]
        with pytest.raises(ValidationError, match=field):
            BasicCredential.model_validate(data)

    @pytest.mark.parametrize("field", ["username", "password"])
    def test_empty_field_raises(self, field):
        data = {"username": "user", "password": "pass", field: ""}
        with pytest.raises(ValidationError, match=f"{field} must not be empty"):
            BasicCredential(**data)

    def test_error_does_not_echo_the_secret(self):
        with pytest.raises(ValidationError) as exc:
            BasicCredential.model_validate({"user": "u", "password": "hunter2"})
        assert "hunter2" not in str(exc.value)

    def test_frozen(self):
        cred = BasicCredential(username="u", password="p")
        with pytest.raises((ValidationError, AttributeError, TypeError)):
            cred.username = "x"  # type: ignore[misc]


class TestApiKeyCredential:
    def test_credential_type(self):
        cred = ApiKeyCredential(api_key="secret")
        assert cred.credential_type == "api_key"

    def test_auth_headers_default(self):
        cred = ApiKeyCredential(api_key="my-key")
        assert cred.auth_headers() == {"X-API-Key": "my-key"}

    def test_auth_headers_custom_name(self):
        cred = ApiKeyCredential(api_key="key", header_name="Authorization")
        assert cred.auth_headers() == {"Authorization": "key"}

    def test_auth_headers_with_prefix(self):
        cred = ApiKeyCredential(
            api_key="key", header_name="Authorization", prefix="Bearer "
        )
        assert cred.auth_headers() == {"Authorization": "Bearer key"}

    def test_to_headers_is_deprecated_and_delegates(self):
        cred = ApiKeyCredential(api_key="key", prefix="Token ")
        with pytest.deprecated_call(match="auth_headers"):
            assert cred.to_headers() == cred.auth_headers()

    def test_missing_api_key_raises(self):
        with pytest.raises(ValidationError, match="api_key"):
            ApiKeyCredential.model_validate({"apikey": "secret"})

    @pytest.mark.parametrize("field", ["api_key", "header_name"])
    def test_empty_field_raises(self, field):
        data = {"api_key": "secret", field: ""}
        with pytest.raises(ValidationError, match=f"{field} must not be empty"):
            ApiKeyCredential(**data)


class TestBearerTokenCredential:
    def test_credential_type(self):
        cred = BearerTokenCredential(token="tok")
        assert cred.credential_type == "bearer_token"

    def test_auth_headers(self):
        cred = BearerTokenCredential(token="mytoken")
        assert cred.auth_headers() == {"Authorization": "Bearer mytoken"}

    def test_to_auth_header_is_deprecated_and_delegates(self):
        cred = BearerTokenCredential(token="mytoken")
        with pytest.deprecated_call(match="auth_headers"):
            assert cred.to_auth_header() == "Bearer mytoken"

    def test_missing_token_raises(self):
        """A token stored under another key no longer yields 'Bearer '."""
        with pytest.raises(ValidationError, match="token"):
            BearerTokenCredential.model_validate({"access_token": "tok"})

    def test_empty_token_raises(self):
        with pytest.raises(ValidationError, match="token must not be empty"):
            BearerTokenCredential(token="")

    def test_is_expired_no_expiry(self):
        cred = BearerTokenCredential(token="tok")
        assert cred.expires_at is None
        assert cred.is_expired() is False

    def test_is_expired_future(self):
        cred = BearerTokenCredential(token="tok", expires_at="2099-01-01T00:00:00Z")
        assert cred.is_expired() is False

    def test_is_expired_past(self):
        cred = BearerTokenCredential(token="tok", expires_at="2000-01-01T00:00:00Z")
        assert cred.is_expired() is True


class TestExpiresAt:
    """``expires_at`` is a timezone-aware datetime, parsed at construction."""

    def test_iso_string_parsed(self):
        cred = BearerTokenCredential(token="t", expires_at="2099-01-01T00:00:00+02:00")
        assert cred.expires_at == datetime(
            2099, 1, 1, tzinfo=timezone(timedelta(hours=2))
        )

    def test_naive_string_read_as_utc(self):
        cred = BearerTokenCredential(token="t", expires_at="2099-01-01T00:00:00")
        assert cred.expires_at == datetime(2099, 1, 1, tzinfo=UTC)

    def test_datetime_accepted(self):
        when = datetime(2099, 1, 1, tzinfo=UTC)
        assert BearerTokenCredential(token="t", expires_at=when).expires_at == when

    @pytest.mark.parametrize("value", ["", None])
    def test_empty_means_unknown(self, value):
        assert BearerTokenCredential(token="t", expires_at=value).expires_at is None

    @pytest.mark.parametrize("value", ["not-a-date", "tomorrow", 1234567890])
    def test_garbage_raises(self, value):
        """An unparsable expiry used to read as 'never expires'; now it fails."""
        with pytest.raises(ValidationError, match="expires_at"):
            BearerTokenCredential(token="t", expires_at=value)

    def test_garbage_raises_on_oauth_client(self):
        with pytest.raises(ValidationError, match="expires_at"):
            OAuthClientCredential(
                client_id="c",
                client_secret="s",
                token_url="u",
                access_token="a",
                expires_at="garbage",
            )


class TestOAuthClientCredential:
    def _make(self, **kwargs):
        defaults = dict(
            client_id="cid",
            client_secret="csec",
            token_url="https://auth.example.com/token",
        )
        defaults.update(kwargs)
        return OAuthClientCredential(**defaults)

    def test_credential_type(self):
        assert self._make().credential_type == "oauth_client"

    def test_needs_refresh_no_token(self):
        cred = self._make()
        assert cred.needs_refresh() is True

    def test_needs_refresh_has_valid_token(self):
        cred = self._make(access_token="tok", expires_at="2099-01-01T00:00:00Z")
        assert cred.needs_refresh() is False

    def test_needs_refresh_expired(self):
        cred = self._make(access_token="tok", expires_at="2000-01-01T00:00:00Z")
        assert cred.needs_refresh() is True

    def test_with_new_token(self):
        cred = self._make()
        updated = cred.with_new_token("newtok", expires_at="2099-01-01T00:00:00Z")
        assert updated.access_token == "newtok"
        assert updated.client_id == "cid"
        assert updated.expires_at == datetime(2099, 1, 1, tzinfo=UTC)
        assert isinstance(updated, OAuthClientCredential)

    def test_with_new_token_accepts_datetime_and_empty(self):
        when = datetime(2099, 1, 1, tzinfo=UTC)
        cred = self._make().with_new_token("t", expires_at=when)
        assert cred.expires_at == when
        assert cred.with_new_token("t2").expires_at is None

    def test_with_new_token_rejects_garbage_expiry(self):
        with pytest.raises(ValueError, match="expires_at"):
            self._make().with_new_token("t", expires_at="garbage")

    @pytest.mark.parametrize(
        ("scopes", "expected"),
        [
            ("read write", ("read", "write")),
            (["read", "write"], ("read", "write")),
            (None, ()),
            ("", ()),
        ],
    )
    def test_scopes(self, scopes, expected):
        """A space-delimited string is split (RFC 6749), not silently dropped."""
        assert self._make(scopes=scopes).scopes == expected

    def test_auth_headers(self):
        cred = self._make(access_token="mytoken")
        assert cred.auth_headers() == {"Authorization": "Bearer mytoken"}

    def test_auth_headers_without_token_raises(self):
        """No 'Bearer ' header for a credential that has not been exchanged."""
        with pytest.raises(CredentialValidationError, match="no access_token"):
            self._make().auth_headers()

    def test_to_headers_is_deprecated(self):
        cred = self._make(access_token="mytoken")
        with pytest.deprecated_call(match="auth_headers"):
            assert cred.to_headers() == {"Authorization": "Bearer mytoken"}

    @pytest.mark.parametrize("field", ["client_id", "client_secret", "token_url"])
    def test_missing_field_raises(self, field):
        data = {"client_id": "c", "client_secret": "s", "token_url": "u"}
        del data[field]
        with pytest.raises(ValidationError, match=field):
            OAuthClientCredential.model_validate(data)

    @pytest.mark.parametrize("field", ["client_id", "client_secret", "token_url"])
    def test_empty_field_raises(self, field):
        with pytest.raises(ValidationError, match=f"{field} must not be empty"):
            self._make(**{field: ""})


class TestCertificateCredential:
    def test_credential_type(self):
        cred = CertificateCredential(cert_data="cert", key_data="key")
        assert cred.credential_type == "certificate"

    @pytest.mark.parametrize("field", ["cert_data", "key_data"])
    def test_either_material_is_enough(self, field):
        assert CertificateCredential(**{field: "pem"}).auth_headers() == {}

    def test_no_material_raises(self):
        with pytest.raises(ValidationError, match="at least cert_data or key_data"):
            CertificateCredential()


class TestRawCredential:
    def test_credential_type(self):
        cred = RawCredential(data={"foo": "bar"})
        assert cred.credential_type == "raw"

    def test_get(self):
        cred = RawCredential(data={"key": "value"})
        assert cred.get("key") == "value"
        assert cred.get("missing") is None
        assert cred.get("missing", "default") == "default"

    def test_auth_headers_empty(self):
        assert RawCredential(data={"token": "t"}).auth_headers() == {}


@pytest.mark.parametrize(
    "cred",
    [
        BasicCredential(username="u", password="p"),
        ApiKeyCredential(api_key="k"),
        BearerTokenCredential(token="t"),
        OAuthClientCredential(client_id="c", client_secret="s", token_url="u"),
        CertificateCredential(key_data="k"),
        RawCredential(data={}),
    ],
    ids=lambda c: type(c).__name__,
)
async def test_validate_is_a_deprecated_noop(cred):
    """Required fields are checked at construction; validate() has nothing left."""
    with pytest.deprecated_call(match="validate"):
        assert await cred.validate() is None


def test_subclass_that_redeclares_a_field_owns_its_rule():
    """The non-empty check lives on the field's type, so an app subclass that
    redeclares ``username: str = ""`` (an optional field in its own auth mode)
    keeps working, while one that inherits the field keeps the check."""

    class OptionalLogin(BasicCredential, frozen=True):
        username: str = ""
        password: str = ""

    class InheritsLogin(BasicCredential, frozen=True):
        pass

    assert OptionalLogin().username == ""
    with pytest.raises(ValidationError, match="username must not be empty"):
        InheritsLogin(username="", password="p")
