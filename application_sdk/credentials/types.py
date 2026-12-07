"""Credential Protocol and built-in typed credential Pydantic models."""

from __future__ import annotations

import base64
from datetime import UTC, datetime
from typing import Annotated, Any, Protocol, runtime_checkable

from pydantic import BaseModel, BeforeValidator, ConfigDict

from application_sdk._logging import get_logger

__all__ = [
    "ApiKeyCredential",
    "BasicCredential",
    "BearerTokenCredential",
    "CertificateCredential",
    "Credential",
    "OAuthClientCredential",
    "RawCredential",
]


logger = get_logger(__name__)

# TODO(credentials): Add AwsCredential and migrate SQL client IAM auth to typed
# credentials to eliminate the v2 fallback entirely.
# TODO(credentials): Add GcsCredential, AdlsCredential if direct cloud credential
# handling is ever needed outside the obstore abstraction.


@runtime_checkable
class Credential(Protocol):
    """Protocol for typed credentials.

    All built-in and custom credential types implement this interface.
    """

    @property
    def credential_type(self) -> str:
        """Type identifier matching the registry key (e.g. 'api_key')."""
        ...

    async def validate(self) -> None:
        """Validate this credential.

        Raises:
            CredentialValidationError: If the credential is invalid.
        """
        ...


def _coerce_expires_at(value: object) -> datetime | None:
    """Parse an expiry into a timezone-aware datetime.

    Accepts ``None`` or ``""`` (no expiry known), a ``datetime`` or an ISO 8601
    string. A naive value is read as UTC. Anything else raises, so an
    unparsable expiry fails at parse time instead of reading as "never
    expires" and leaving a token unrefreshed.
    """
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        expiry = value
    elif isinstance(value, str):
        try:
            expiry = datetime.fromisoformat(value)
        except ValueError:
            raise ValueError("expires_at must be an ISO 8601 datetime") from None
    else:
        raise ValueError(
            f"expires_at must be an ISO 8601 string or a datetime, "
            f"not {type(value).__name__}"
        )
    # A tzinfo whose utcoffset() is None is still naive to Python, and would
    # make the comparison with datetime.now(UTC) raise TypeError.
    if expiry.utcoffset() is None:
        expiry = expiry.replace(tzinfo=UTC)
    return expiry


def _coerce_scopes(value: object) -> object:
    """Accept scopes as a sequence, or as one space-delimited string (RFC 6749 §3.3).

    ``None`` means no scopes are requested.
    """
    if value is None:
        return ()
    if isinstance(value, str):
        return tuple(value.split())
    return value


_ExpiresAt = Annotated[datetime | None, BeforeValidator(_coerce_expires_at)]
_Scopes = Annotated[tuple[str, ...], BeforeValidator(_coerce_scopes)]


def _is_past(expiry: datetime | None) -> bool:
    return expiry is not None and datetime.now(UTC) >= expiry


# ---------------------------------------------------------------------------
# Built-in credential types
# ---------------------------------------------------------------------------


class BasicCredential(BaseModel, frozen=True):
    """Username + password credential."""

    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    username: str
    password: str

    @property
    def credential_type(self) -> str:
        return "basic"

    def to_auth_header(self) -> str:
        """Return a Basic Authorization header value (base64-encoded)."""

        token = base64.b64encode(f"{self.username}:{self.password}".encode()).decode()
        return f"Basic {token}"

    async def validate(self) -> None:  # pyright: ignore[reportIncompatibleMethodOverride]
        from application_sdk.credentials.errors import (  # noqa: PLC0415 — circular: credentials/__init__.py loads sibling modules
            CredentialValidationError,
        )

        if not self.username:
            raise CredentialValidationError(
                "BasicCredential.username must not be empty",
                credential_name="basic",
            )
        if not self.password:
            raise CredentialValidationError(
                "BasicCredential.password must not be empty",
                credential_name="basic",
            )


class ApiKeyCredential(BaseModel, frozen=True):
    """API key credential."""

    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    api_key: str
    header_name: str = "X-API-Key"
    prefix: str = ""

    @property
    def credential_type(self) -> str:
        return "api_key"

    def to_headers(self) -> dict[str, str]:
        """Return HTTP headers dict for this API key."""
        value = f"{self.prefix}{self.api_key}" if self.prefix else self.api_key
        return {self.header_name: value}

    async def validate(self) -> None:  # pyright: ignore[reportIncompatibleMethodOverride]
        from application_sdk.credentials.errors import (  # noqa: PLC0415 — circular: credentials/__init__.py loads sibling modules
            CredentialValidationError,
        )

        if not self.api_key:
            raise CredentialValidationError(
                "ApiKeyCredential.api_key must not be empty",
                credential_name="api_key",
            )


class BearerTokenCredential(BaseModel, frozen=True):
    """Bearer token credential."""

    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    token: str
    expires_at: _ExpiresAt = None
    """Token expiry (timezone-aware), or ``None`` when no expiry is known."""

    @property
    def credential_type(self) -> str:
        return "bearer_token"

    def to_auth_header(self) -> str:
        """Return a Bearer Authorization header value."""
        return f"Bearer {self.token}"

    def is_expired(self) -> bool:
        """Check whether the token has expired.

        Returns False if ``expires_at`` is ``None`` (no expiry known).
        """
        return _is_past(self.expires_at)

    async def validate(self) -> None:  # pyright: ignore[reportIncompatibleMethodOverride]
        from application_sdk.credentials.errors import (  # noqa: PLC0415 — circular: credentials/__init__.py loads sibling modules
            CredentialValidationError,
        )

        if not self.token:
            raise CredentialValidationError(
                "BearerTokenCredential.token must not be empty",
                credential_name="bearer_token",
            )


class OAuthClientCredential(BaseModel, frozen=True):
    """OAuth 2.0 client credential."""

    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    client_id: str
    client_secret: str
    token_url: str
    scopes: _Scopes = ()
    """Requested scopes. A space-delimited string is split into its scopes."""
    access_token: str = ""
    refresh_token: str = ""
    expires_at: _ExpiresAt = None
    """Expiry of ``access_token`` (timezone-aware), or ``None`` when unknown."""

    @property
    def credential_type(self) -> str:
        return "oauth_client"

    def needs_refresh(self) -> bool:
        """Return True if there is no valid access token."""
        if not self.access_token:
            return True
        return _is_past(self.expires_at)

    def with_new_token(
        self,
        access_token: str,
        expires_at: datetime | str | None = "",
        refresh_token: str = "",
    ) -> OAuthClientCredential:
        """Return a new instance with updated token fields.

        ``expires_at`` takes a datetime or an ISO 8601 string; ``None`` or
        ``""`` means no expiry is known. An unparsable value raises
        ``ValueError``.
        """
        return self.model_copy(
            update={
                "access_token": access_token,
                "expires_at": _coerce_expires_at(expires_at),
                "refresh_token": refresh_token or self.refresh_token,
            }
        )

    def to_headers(self) -> dict[str, str]:
        """Return HTTP headers dict using the current access token."""
        return {"Authorization": f"Bearer {self.access_token}"}

    async def validate(self) -> None:  # pyright: ignore[reportIncompatibleMethodOverride]
        from application_sdk.credentials.errors import (  # noqa: PLC0415 — circular: credentials/__init__.py loads sibling modules
            CredentialValidationError,
        )

        if not self.client_id:
            raise CredentialValidationError(
                "OAuthClientCredential.client_id must not be empty",
                credential_name="oauth_client",
            )
        if not self.client_secret:
            raise CredentialValidationError(
                "OAuthClientCredential.client_secret must not be empty",
                credential_name="oauth_client",
            )
        if not self.token_url:
            raise CredentialValidationError(
                "OAuthClientCredential.token_url must not be empty",
                credential_name="oauth_client",
            )


class CertificateCredential(BaseModel, frozen=True):
    """Certificate-based credential (mTLS / client cert)."""

    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    cert_data: str = ""
    """PEM-encoded certificate data."""

    key_data: str = ""
    """PEM-encoded private key data."""

    ca_data: str = ""
    """PEM-encoded CA bundle data."""

    passphrase: str = ""
    """Passphrase for the private key (empty if none)."""

    @property
    def credential_type(self) -> str:
        return "certificate"

    async def validate(self) -> None:  # pyright: ignore[reportIncompatibleMethodOverride]
        from application_sdk.credentials.errors import (  # noqa: PLC0415 — circular: credentials/__init__.py loads sibling modules
            CredentialValidationError,
        )

        if not self.cert_data and not self.key_data:
            raise CredentialValidationError(
                "CertificateCredential must have at least cert_data or key_data",
                credential_name="certificate",
            )


class RawCredential(BaseModel, frozen=True):
    """Wrapper for raw dict credentials (legacy / unknown types).

    Used when the resolver encounters a credential_guid with
    credential_type="unknown" and no registered parser is available.
    """

    model_config = ConfigDict(
        frozen=True, arbitrary_types_allowed=True, hide_input_in_errors=True
    )

    data: dict[str, Any]

    @property
    def credential_type(self) -> str:
        return "raw"

    async def validate(self) -> None:  # pyright: ignore[reportIncompatibleMethodOverride]
        pass

    def get(self, key: str, default: Any = None) -> Any:
        """Get a field from the raw credential dict."""
        return self.data.get(key, default)


# ---------------------------------------------------------------------------
# Parser functions for built-in types
# ---------------------------------------------------------------------------


def _parse_basic(data: dict[str, Any]) -> BasicCredential:
    return BasicCredential(
        username=data.get("username", ""),
        password=data.get("password", ""),
    )


def _parse_api_key(data: dict[str, Any]) -> ApiKeyCredential:
    return ApiKeyCredential(
        api_key=data.get("api_key", ""),
        header_name=data.get("header_name", "X-API-Key"),
        prefix=data.get("prefix", ""),
    )


def _parse_bearer_token(data: dict[str, Any]) -> BearerTokenCredential:
    return BearerTokenCredential(
        token=data.get("token", ""),
        expires_at=data.get("expires_at"),
    )


def _parse_oauth_client(data: dict[str, Any]) -> OAuthClientCredential:
    return OAuthClientCredential(
        client_id=data.get("client_id", ""),
        client_secret=data.get("client_secret", ""),
        token_url=data.get("token_url", ""),
        scopes=data.get("scopes", ()),
        access_token=data.get("access_token", ""),
        refresh_token=data.get("refresh_token", ""),
        expires_at=data.get("expires_at"),
    )


def _parse_certificate(data: dict[str, Any]) -> CertificateCredential:
    return CertificateCredential(
        cert_data=data.get("cert_data", ""),
        key_data=data.get("key_data", ""),
        ca_data=data.get("ca_data", ""),
        passphrase=data.get("passphrase", ""),
    )
