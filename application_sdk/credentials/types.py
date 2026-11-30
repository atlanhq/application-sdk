"""Credential Protocol and built-in typed credential Pydantic models.

Every built-in type checks its required fields when it is constructed or
parsed: a missing or empty ``username``, ``password``, ``token``,
``api_key``, ``client_id``, ``client_secret`` or ``token_url`` raises a
pydantic ``ValidationError`` (``CredentialParseError`` through the registry and
resolver). A secret stored under the wrong key fails where it is resolved, not
later as a source-side 401.
"""

from __future__ import annotations

import base64
from datetime import UTC, datetime
from typing import Annotated, Any, Protocol, runtime_checkable

from pydantic import (
    AfterValidator,
    BeforeValidator,
    ConfigDict,
    ValidationInfo,
    model_validator,
)
from typing_extensions import Self, deprecated

from application_sdk._logging import get_logger
from application_sdk.credentials._base import _TypedCredentialModel

__all__ = [
    "ApiKeyCredential",
    "BasicCredential",
    "BearerTokenCredential",
    "CertificateCredential",
    "Credential",
    "OAuthClientCredential",
    "RawCredential",
]


# Kept as module attributes: both were importable before expires_at parsing
# moved to construction, which left this module nothing to log.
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

    def auth_headers(self) -> dict[str, str]:
        """Return the HTTP headers that authenticate a request with this credential.

        Empty for a credential that does not authenticate through headers
        (a certificate, an SSH key, a raw dict).
        """
        ...

    @deprecated(
        "Credential.validate() is deprecated and will be removed in v4.0.0; "
        "use field validation at construction instead (a missing or empty "
        "required field raises when the credential is built or parsed)."
    )
    async def validate(self) -> None:
        """Validate this credential.

        .. deprecated:: 3.61
            Built-in types check their required fields at construction, and
            their ``validate()`` is a no-op. Will be removed in v4.0.0.

        Raises:
            CredentialValidationError: If the credential is invalid.
        """
        ...


# ---------------------------------------------------------------------------
# Shared field helpers
# ---------------------------------------------------------------------------


def _require_non_empty(value: str, info: ValidationInfo) -> str:
    if not value:
        raise ValueError(f"{info.field_name} must not be empty")
    return value


#: A required string that must not be empty. The check is part of the field's
#: type, so a subclass that redeclares the field (e.g. ``token_url: str = ""``)
#: replaces it along with the default.
_NonEmptyStr = Annotated[str, AfterValidator(_require_non_empty)]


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
    if expiry.tzinfo is None:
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


class BasicCredential(_TypedCredentialModel, frozen=True):
    """Username + password credential."""

    model_config = ConfigDict(frozen=True)

    username: _NonEmptyStr
    password: _NonEmptyStr

    @property
    def credential_type(self) -> str:
        return "basic"

    def auth_headers(self) -> dict[str, str]:
        """Return a Basic ``Authorization`` header (base64-encoded)."""
        token = base64.b64encode(f"{self.username}:{self.password}".encode()).decode()
        return {"Authorization": f"Basic {token}"}

    @deprecated(
        "BasicCredential.to_auth_header() is deprecated and will be removed in "
        "v4.0.0. Use auth_headers(), which every credential type implements: "
        "auth_headers()['Authorization']."
    )
    def to_auth_header(self) -> str:
        """Return a Basic Authorization header value (base64-encoded).

        .. deprecated:: 3.61
            Use :meth:`auth_headers`. Will be removed in v4.0.0.
        """
        return self.auth_headers()["Authorization"]


class ApiKeyCredential(_TypedCredentialModel, frozen=True):
    """API key credential."""

    model_config = ConfigDict(frozen=True)

    api_key: _NonEmptyStr
    header_name: _NonEmptyStr = "X-API-Key"
    prefix: str = ""

    @property
    def credential_type(self) -> str:
        return "api_key"

    def auth_headers(self) -> dict[str, str]:
        """Return ``{header_name: prefix + api_key}``."""
        value = f"{self.prefix}{self.api_key}" if self.prefix else self.api_key
        return {self.header_name: value}

    @deprecated(
        "ApiKeyCredential.to_headers() is deprecated and will be removed in "
        "v4.0.0. Use auth_headers(), which every credential type implements."
    )
    def to_headers(self) -> dict[str, str]:
        """Return HTTP headers dict for this API key.

        .. deprecated:: 3.61
            Use :meth:`auth_headers`. Will be removed in v4.0.0.
        """
        return self.auth_headers()


class BearerTokenCredential(_TypedCredentialModel, frozen=True):
    """Bearer token credential."""

    model_config = ConfigDict(frozen=True)

    token: _NonEmptyStr
    expires_at: _ExpiresAt = None
    """Token expiry (timezone-aware), or ``None`` when no expiry is known."""

    @property
    def credential_type(self) -> str:
        return "bearer_token"

    def auth_headers(self) -> dict[str, str]:
        """Return a Bearer ``Authorization`` header."""
        return {"Authorization": f"Bearer {self.token}"}

    @deprecated(
        "BearerTokenCredential.to_auth_header() is deprecated and will be "
        "removed in v4.0.0. Use auth_headers(), which every credential type "
        "implements: auth_headers()['Authorization']."
    )
    def to_auth_header(self) -> str:
        """Return a Bearer Authorization header value.

        .. deprecated:: 3.61
            Use :meth:`auth_headers`. Will be removed in v4.0.0.
        """
        return self.auth_headers()["Authorization"]

    def is_expired(self) -> bool:
        """Check whether the token has expired.

        Returns False if ``expires_at`` is ``None`` (no expiry known).
        """
        return _is_past(self.expires_at)


class OAuthClientCredential(_TypedCredentialModel, frozen=True):
    """OAuth 2.0 client credential."""

    model_config = ConfigDict(frozen=True)

    client_id: _NonEmptyStr
    client_secret: _NonEmptyStr
    token_url: _NonEmptyStr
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
    ) -> Self:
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

    def auth_headers(self) -> dict[str, str]:
        """Return a Bearer ``Authorization`` header for the current access token.

        Raises:
            CredentialValidationError: If no access token has been obtained
                yet. Exchange the client credentials first, e.g. with
                :class:`~application_sdk.credentials.oauth.OAuthTokenService`.
        """
        if not self.access_token:
            from application_sdk.credentials.errors import (  # noqa: PLC0415 — circular: credentials/__init__.py loads sibling modules
                CredentialValidationError,
            )

            raise CredentialValidationError(
                f"{type(self).__name__} has no access_token; exchange the "
                "client credentials first (OAuthTokenService.get_headers())",
                credential_name=self.credential_type,
            )
        return {"Authorization": f"Bearer {self.access_token}"}

    @deprecated(
        "OAuthClientCredential.to_headers() is deprecated and will be removed "
        "in v4.0.0. Use auth_headers(), which every credential type implements "
        "and which raises instead of sending 'Bearer ' when no access token "
        "has been obtained."
    )
    def to_headers(self) -> dict[str, str]:
        """Return HTTP headers dict using the current access token.

        .. deprecated:: 3.61
            Use :meth:`auth_headers`. Will be removed in v4.0.0.
        """
        return {"Authorization": f"Bearer {self.access_token}"}


class CertificateCredential(_TypedCredentialModel, frozen=True):
    """Certificate-based credential (mTLS / client cert)."""

    model_config = ConfigDict(frozen=True)

    cert_data: str = ""
    """PEM-encoded certificate data."""

    key_data: str = ""
    """PEM-encoded private key data."""

    ca_data: str = ""
    """PEM-encoded CA bundle data."""

    passphrase: str = ""
    """Passphrase for the private key (empty if none)."""

    @model_validator(mode="after")
    def _check_material(self) -> Self:
        if not self.cert_data and not self.key_data:
            raise ValueError(
                f"{type(self).__name__} must have at least cert_data or key_data"
            )
        return self

    @property
    def credential_type(self) -> str:
        return "certificate"

    def auth_headers(self) -> dict[str, str]:
        """Return ``{}``: a certificate authenticates the TLS connection, not a header."""
        return {}


class RawCredential(_TypedCredentialModel, frozen=True):
    """Wrapper for raw dict credentials (legacy / unknown types).

    Used when the resolver encounters a credential_guid with
    credential_type="unknown" and no registered parser is available.
    """

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    data: dict[str, Any]

    @property
    def credential_type(self) -> str:
        return "raw"

    def auth_headers(self) -> dict[str, str]:
        """Return ``{}``: a raw dict carries no known header shape."""
        return {}

    def get(self, key: str, default: Any = None) -> Any:
        """Get a field from the raw credential dict."""
        return self.data.get(key, default)


# ---------------------------------------------------------------------------
# Parser functions for built-in types
# ---------------------------------------------------------------------------
#
# Each hands the stored dict straight to pydantic: a missing required key or an
# empty value raises (CredentialParseError through the registry) instead of
# defaulting to "". Unknown keys (e.g. "type") are ignored.


def _parse_basic(data: dict[str, Any]) -> BasicCredential:
    return BasicCredential.model_validate(data)


def _parse_api_key(data: dict[str, Any]) -> ApiKeyCredential:
    return ApiKeyCredential.model_validate(data)


def _parse_bearer_token(data: dict[str, Any]) -> BearerTokenCredential:
    return BearerTokenCredential.model_validate(data)


def _parse_oauth_client(data: dict[str, Any]) -> OAuthClientCredential:
    return OAuthClientCredential.model_validate(data)


def _parse_certificate(data: dict[str, Any]) -> CertificateCredential:
    return CertificateCredential.model_validate(data)
