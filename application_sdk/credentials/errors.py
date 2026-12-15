"""Credential exception hierarchy.

Domain errors from the credentials subsystem.  Each specialised class inherits
from the appropriate categorical leaf (first base, so ``category`` ClassVar
resolves there first) and from ``CredentialError`` (second base, so
``except CredentialError:`` domain-catch blocks keep working).

MRO convention: categorical leaf first, domain base second.
"""

from dataclasses import dataclass
from typing import ClassVar

from application_sdk import _deprecation
from application_sdk.errors import _legacy_codes
from application_sdk.errors._legacy_codes import ErrorCode
from application_sdk.errors.base import AppError, _LegacyErrorCodeMixin

# Re-exported: importable from here before FND-4917 moved __str__ to the mixin.
from application_sdk.errors.base import sanitize_cause_repr as sanitize_cause_repr
from application_sdk.errors.categories import Audience, FailureCategory
from application_sdk.errors.leaves import AuthError, InvalidInputError, NotFoundError

__all__ = [
    "AgentJsonKeyMismatchError",
    "AtlanCredentialTypeError",
    "CredentialError",
    "CredentialNotFoundError",
    "CredentialParseError",
    "CredentialResolvableTypeError",
    "CredentialRoutingError",
    "CredentialValidationError",
]


# ---------------------------------------------------------------------------
# Routing / type-check errors (simple typed leaves — no custom __init__)
# ---------------------------------------------------------------------------


@dataclass(kw_only=True)
class CredentialResolvableTypeError(InvalidInputError):
    """source is not a CredentialResolvable (missing extraction_method / agent_json / credential_guid)."""

    code: ClassVar[str] = "INVALID_INPUT_CREDENTIAL_RESOLVABLE_TYPE"
    message: str = "Expected a CredentialResolvable (with extraction_method, agent_json, credential_guid)"
    field: str | None = "source"


@dataclass(kw_only=True)
class CredentialRoutingError(InvalidInputError):
    """No routable credential source present in input."""

    code: ClassVar[str] = "INVALID_INPUT_CREDENTIAL_ROUTING"
    message: str = (
        "No routable credential source: need extraction_method='agent' with a "
        "non-empty agent_json, or extraction_method='direct' (or a miner's "
        "'query_history' / 's3') with a non-empty credential_guid"
    )
    field: str | None = "extraction_method"


@dataclass(kw_only=True)
class AtlanCredentialTypeError(InvalidInputError):
    """Credential is not an AtlanApiToken or AtlanOAuthClient."""

    code: ClassVar[str] = "INVALID_INPUT_ATLAN_CREDENTIAL_TYPE"
    message: str = (
        "Unsupported Atlan credential type; expected AtlanApiToken or AtlanOAuthClient"
    )
    field: str | None = "credential"


@dataclass(kw_only=True)
class CredentialError(_LegacyErrorCodeMixin, AuthError):
    """Generic credential-subsystem failure (category=AUTH).

    Use more specific subclasses when the failure mode is known. A subclass
    with the same constructor sets ``_CATEGORICAL_BASE`` to its categorical
    leaf and delegates to this ``__init__`` in one call instead of copying the
    body. It restates the signature: the leaf comes first in the MRO, so
    inheriting would pick the leaf's generated keyword-only ``__init__``.
    """

    credential_name: str | None = None

    code: ClassVar[str] = "AUTH_CREDENTIAL"
    _STR_FIELDS: ClassVar[tuple[tuple[str, str], ...]] = (
        ("credential_name", "credential"),
    )
    #: The categorical leaf whose generated ``__init__`` this one runs.
    _CATEGORICAL_BASE: ClassVar[type[AppError]] = AuthError

    # Intentional: dataclass fields define the wire-evidence schema; custom __init__ preserves positional-message compat.
    def __init__(
        self,
        message: str,
        *,
        credential_name: str | None = None,
        cause: Exception | None = None,
        error_code: ErrorCode | None = None,
    ) -> None:
        self._CATEGORICAL_BASE.__init__(self, message=message, cause=cause)
        self.credential_name = credential_name
        self._set_legacy_error_code(error_code)


@dataclass(kw_only=True)
class CredentialNotFoundError(NotFoundError, CredentialError):
    """The requested credential was not found in the secret store or registry.

    Categorical parent is ``NotFoundError`` (category=NOT_FOUND); domain
    parent is ``CredentialError`` so ``except CredentialError:`` still catches.
    """

    code: ClassVar[str] = "NOT_FOUND_CREDENTIAL"
    # conformance: ignore[P002] the AppError parents disagree; declared so base order cannot pick it
    category: ClassVar[FailureCategory] = FailureCategory.NOT_FOUND
    default_retryable: ClassVar[bool] = False
    audience: ClassVar[Audience] = Audience.USER

    def __init__(self, credential_name: str) -> None:
        NotFoundError.__init__(
            self, message=f"Credential '{credential_name}' not found"
        )
        self.credential_name = credential_name


@dataclass(kw_only=True)
class CredentialParseError(InvalidInputError, CredentialError):
    """Credential data could not be parsed (malformed payload).

    Categorical parent is ``InvalidInputError`` (category=INVALID_INPUT);
    domain parent is ``CredentialError``.
    """

    code: ClassVar[str] = "INVALID_INPUT_CREDENTIAL_PARSE"
    # conformance: ignore[P002] the AppError parents disagree; declared so base order cannot pick it
    category: ClassVar[FailureCategory] = FailureCategory.INVALID_INPUT
    default_retryable: ClassVar[bool] = False
    audience: ClassVar[Audience] = Audience.USER
    _CATEGORICAL_BASE: ClassVar[type[AppError]] = InvalidInputError

    def __init__(
        self,
        message: str,
        *,
        credential_name: str | None = None,
        cause: Exception | None = None,
        error_code: ErrorCode | None = None,
    ) -> None:
        CredentialError.__init__(
            self,
            message,
            credential_name=credential_name,
            cause=cause,
            error_code=error_code,
        )


@dataclass(kw_only=True)
class AgentJsonKeyMismatchError(CredentialError):
    """A sealed SDR ``agent_json`` names a worker key this worker does not hold.

    The envelope's ``kid`` matches none of the worker's keys (current, or the
    previous ones during a rotation). Retryable, unlike a damaged envelope
    (:class:`CredentialParseError`): during a rolling rotation another replica
    may already hold the key, so a retry can open it. Category ``AUTH`` and
    audience ``USER``: when it persists, the agent's secret changed without
    ``ATLAN_SDR_AGENT_JSON_PREVIOUS_KEY_SEED``, and the run must be dispatched
    again. A :class:`CredentialError`, so credential ``except`` blocks catch it.
    """

    code: ClassVar[str] = "AUTH_AGENT_JSON_KEY_MISMATCH"
    default_retryable: ClassVar[bool] = True

    def __init__(
        self,
        message: str,
        *,
        credential_name: str | None = None,
        cause: Exception | None = None,
        error_code: ErrorCode | None = None,
    ) -> None:
        CredentialError.__init__(
            self,
            message,
            credential_name=credential_name,
            cause=cause,
            error_code=error_code,
        )


@dataclass(kw_only=True)
class CredentialValidationError(InvalidInputError, CredentialError):
    """Credential failed schema or business-rule validation.

    Categorical parent is ``InvalidInputError`` (category=INVALID_INPUT);
    domain parent is ``CredentialError``.
    """

    code: ClassVar[str] = "INVALID_INPUT_CREDENTIAL_VALIDATION"
    # conformance: ignore[P002] the AppError parents disagree; declared so base order cannot pick it
    category: ClassVar[FailureCategory] = FailureCategory.INVALID_INPUT
    default_retryable: ClassVar[bool] = False
    audience: ClassVar[Audience] = Audience.USER
    _CATEGORICAL_BASE: ClassVar[type[AppError]] = InvalidInputError

    def __init__(
        self,
        message: str,
        *,
        credential_name: str | None = None,
        cause: Exception | None = None,
        error_code: ErrorCode | None = None,
    ) -> None:
        CredentialError.__init__(
            self,
            message,
            credential_name=credential_name,
            cause=cause,
            error_code=error_code,
        )


#: The AAF-* constants this module imported before FND-4299, kept importable
#: from here with a warning until v4.0.0. Literal per entry: the surface gate
#: and gen-deprecations read this table statically.
_DEPRECATED_CONSTANTS: dict[str, tuple[str, str]] = {
    "CREDENTIAL_ERROR": (
        "the code ClassVar of a typed application_sdk.errors.AppError subclass",
        "AAF-* codes are a second error vocabulary beside code",
    ),
    "CREDENTIAL_NOT_FOUND": (
        "the code ClassVar of a typed application_sdk.errors.AppError subclass",
        "AAF-* codes are a second error vocabulary beside code",
    ),
    "CREDENTIAL_PARSE_ERROR": (
        "the code ClassVar of a typed application_sdk.errors.AppError subclass",
        "AAF-* codes are a second error vocabulary beside code",
    ),
    "CREDENTIAL_VALIDATION_ERROR": (
        "the code ClassVar of a typed application_sdk.errors.AppError subclass",
        "AAF-* codes are a second error vocabulary beside code",
    ),
}

__getattr__ = _deprecation.deprecated_module_getattr(
    __name__,
    _DEPRECATED_CONSTANTS,
    remove_in="4.0.0",
    resolve=lambda name: getattr(_legacy_codes, name),
)
