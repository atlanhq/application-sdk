"""CredentialTypeRegistry — maps credential_type strings to classes and parsers."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, get_args

from pydantic import ValidationError
from pydantic_core.core_schema import ErrorType

from application_sdk.credentials.atlan import (
    AtlanApiToken,
    AtlanOAuthClient,
    _parse_atlan_api_token,
    _parse_atlan_oauth_client,
)
from application_sdk.credentials.errors import CredentialParseError
from application_sdk.credentials.git import (
    GitSshCredential,
    GitTokenCredential,
    _parse_git_ssh,
    _parse_git_token,
)
from application_sdk.credentials.types import Credential

__all__ = [
    "CredentialParser",
    "CredentialTypeRegistry",
    "get_registry",
    "register_credential_type",
]


# Type alias for a parser function
CredentialParser = Callable[[dict[str, Any]], Credential]


class CredentialTypeRegistry:
    """Singleton registry mapping credential_type strings to (class, parser) pairs.

    Built-in types are auto-registered on first access. Custom credential types
    can be added with ``register_credential_type()``.
    """

    _instance: CredentialTypeRegistry | None = None
    _initialized: bool = False

    def __new__(cls) -> CredentialTypeRegistry:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._registry: dict[str, tuple[type, CredentialParser]] = {}
            cls._instance._initialized = False
        return cls._instance

    def _ensure_initialized(self) -> None:
        if self._initialized:
            return
        self._initialized = True
        self._register_builtins()

    def _register_builtins(self) -> None:
        from application_sdk.credentials.types import (  # noqa: PLC0415 — circular: credentials/__init__.py loads sibling modules
            ApiKeyCredential,
            BasicCredential,
            BearerTokenCredential,
            CertificateCredential,
            OAuthClientCredential,
            _parse_api_key,
            _parse_basic,
            _parse_bearer_token,
            _parse_certificate,
            _parse_oauth_client,
        )

        builtins: list[tuple[str, type, CredentialParser]] = [
            ("basic", BasicCredential, _parse_basic),
            ("api_key", ApiKeyCredential, _parse_api_key),
            ("bearer_token", BearerTokenCredential, _parse_bearer_token),
            ("oauth_client", OAuthClientCredential, _parse_oauth_client),
            ("certificate", CertificateCredential, _parse_certificate),
            ("git_ssh", GitSshCredential, _parse_git_ssh),
            ("git_token", GitTokenCredential, _parse_git_token),
            ("atlan_api_token", AtlanApiToken, _parse_atlan_api_token),
            ("atlan_oauth_client", AtlanOAuthClient, _parse_atlan_oauth_client),
        ]
        for name, cls, parser in builtins:
            self._registry[name] = (cls, parser)

    def register_credential_type(
        self,
        name: str,
        cls: type,
        parser: CredentialParser,
    ) -> None:
        """Register a custom credential type.

        Args:
            name: The ``credential_type`` string (e.g. ``"my_custom_cred"``).
            cls: The credential dataclass.
            parser: A callable ``(dict) -> Credential`` that constructs the class.
        """
        self._ensure_initialized()
        self._registry[name] = (cls, parser)

    def parse(self, type_name: str, data: dict[str, Any]) -> Credential:
        """Parse a raw dict into a typed Credential.

        Args:
            type_name: The ``credential_type`` string.
            data: Raw credential data from the secret store.

        Returns:
            A typed Credential instance.

        Raises:
            CredentialParseError: If ``type_name`` is not registered or parsing fails.
        """
        self._ensure_initialized()

        entry = self._registry.get(type_name)
        if entry is None:
            raise CredentialParseError(
                f"No parser registered for credential type '{type_name}'",
            )
        cls, parser = entry
        # No parser failure is quoted or chained as the cause: its text can
        # carry the raw secret dict, and a CredentialParseError's message and
        # cause both reach logs and FailureDetails. A ValidationError is
        # summarised field by field; anything else is named by type only.
        try:
            return parser(data)
        except ValidationError as exc:
            raise CredentialParseError(
                f"Failed to parse credential of type '{type_name}': "
                f"{_describe_validation_error(exc, trusted=_is_sdk_class(cls))}",
            ) from None
        # conformance: ignore[E004] always re-raises as CredentialParseError; exception is never swallowed
        except Exception as exc:  # noqa: BLE001 — re-raised as CredentialParseError, named by type only: its message can quote the secret
            raise CredentialParseError(
                f"Failed to parse credential of type '{type_name}': "
                f"parser raised {type(exc).__name__}",
            ) from None

    def get_class(self, type_name: str) -> type | None:
        """Return the class registered for ``type_name``, or None."""
        self._ensure_initialized()
        entry = self._registry.get(type_name)
        return entry[0] if entry else None

    def registered_types(self) -> list[str]:
        """Return a sorted list of all registered type names."""
        self._ensure_initialized()
        return sorted(self._registry.keys())


#: pydantic-core's own error types. Their messages are fixed templates filled
#: from the schema (lengths, allowed literals), never from the input, except
#: for the two whose text is whatever a validator author wrote.
_TEMPLATED_ERROR_TYPES: frozenset[str] = frozenset(get_args(ErrorType)) - {
    "value_error",
    "assertion_error",
}


def _is_sdk_class(cls: type) -> bool:
    """Whether ``cls`` is a built-in credential, whose validator messages the SDK wrote."""
    return cls.__module__.startswith("application_sdk.credentials.")


def _describe_validation_error(exc: ValidationError, *, trusted: bool) -> str:
    """Summarise a ValidationError as ``field: reason`` pairs, without input values.

    A pydantic template message is kept. A validator's own message (a
    ``ValueError``, an assertion, a ``PydanticCustomError``) is kept only when
    ``trusted`` (an SDK credential type); for a custom type it can quote the
    value it rejected (``ValueError(f"bad token: {v}")``), so only its error
    type is reported.
    """
    parts = []
    for error in exc.errors(
        include_url=False, include_input=False, include_context=False
    ):
        loc = ".".join(str(part) for part in error["loc"]) or "credential"
        reason = (
            error["msg"]
            if trusted or error["type"] in _TEMPLATED_ERROR_TYPES
            else error["type"]
        )
        parts.append(f"{loc}: {reason}")
    return "; ".join(parts)


# Module-level singleton accessor
def get_registry() -> CredentialTypeRegistry:
    """Return the global CredentialTypeRegistry singleton."""
    return CredentialTypeRegistry()


def register_credential_type(
    name: str,
    cls: type,
    parser: CredentialParser,
) -> None:
    """Register a custom credential type in the global registry.

    Convenience wrapper around ``get_registry().register_credential_type()``.
    """
    get_registry().register_credential_type(name, cls, parser)
