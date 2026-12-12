"""Typed error leaves for the Azure client family."""

from __future__ import annotations

import socket
from dataclasses import dataclass
from typing import ClassVar

from azure.core.exceptions import (
    ClientAuthenticationError,
    ServiceRequestError,
    ServiceResponseError,
)
from typing_extensions import deprecated

from application_sdk.credentials.errors import (
    CredentialError,
    CredentialParseError,
    CredentialValidationError,
)
from application_sdk.errors.leaves import (
    AuthError,
    DependencyUnavailableError,
    InvalidInputError,
    SourceUnavailableError,
)

__all__ = [
    "AzureClientAuthError",
    "AzureClientUnreachableError",
    "AzureConnectionError",
    "AzureCredentialError",
    "AzureCredentialParseError",
    "AzureCredentialTypeError",
    "AzureInputValidationError",
    "AzureServiceError",
]


@dataclass(kw_only=True)
class AzureCredentialParseError(CredentialParseError):
    """Azure credential parsing or validation failed.

    A :class:`~application_sdk.credentials.errors.CredentialParseError`, so it
    carries that class's code (``INVALID_INPUT_CREDENTIAL_PARSE``) and
    ``except CredentialError`` catches it. Before FND-4298 it had its own code,
    ``INVALID_INPUT_AZURE_CREDENTIALS_PARSE``.
    """

    # Restated, not new: the code CredentialParseError carries. Conformance
    # P003 reads only a class's own body; test_errors pins the two equal.
    code: ClassVar[str] = "INVALID_INPUT_CREDENTIAL_PARSE"

    message: str = "Azure credential parsing failed"
    field: str | None = "credentials"
    received_auth_type: str | None = None
    validation_errors: str | None = None


@dataclass(kw_only=True)
class AzureCredentialTypeError(CredentialValidationError):
    """Azure credential has invalid parameter types.

    A :class:`~application_sdk.credentials.errors.CredentialValidationError`,
    so ``except CredentialError`` catches it; it keeps its own code.
    """

    code: ClassVar[str] = "INVALID_INPUT_AZURE_CREDENTIAL_TYPE"
    message: str = "Invalid credential parameter types"
    field: str | None = "credentials"


@dataclass(kw_only=True)
class AzureCredentialError(CredentialError):
    """Azure credential authentication failed.

    A :class:`~application_sdk.credentials.errors.CredentialError` (category
    ``AUTH``), so ``except CredentialError`` catches it.
    """

    code: ClassVar[str] = "AUTH_AZURE_CREDENTIAL"
    message: str = "Azure credential authentication failed"


@dataclass(kw_only=True)
class AzureClientAuthError(AuthError):
    """Azure rejected the client's credentials, or the client is closed.

    Before FND-6193 a transport failure (DNS, connection reset, timeout) was
    raised as this error too; it is now :class:`AzureClientUnreachableError`.
    """

    code: ClassVar[str] = "AUTH_AZURE_CLIENT"
    message: str = "Azure client authentication failed"


@dataclass(kw_only=True)
class AzureClientUnreachableError(SourceUnavailableError):
    """The Azure client could not reach Azure; retryable, not an auth failure.

    A name-resolution failure, a refused or reset connection, or a timeout
    before Azure answered.

    ``SOURCE_UNAVAILABLE`` (retryable, USER audience), not ``AUTH``: the
    request never got an answer, so nothing says the service-principal
    credentials are wrong. Not ``DEPENDENCY_UNAVAILABLE`` either: the token
    endpoint is the customer's tenant and its auth path, not an Atlan-internal
    service, and ADR-0013 puts a timeout waiting on a source's login under
    ``SOURCE_UNAVAILABLE``, as ``SqlClientConnectTimeoutError`` does.
    """

    code: ClassVar[str] = "SOURCE_UNAVAILABLE_AZURE_CLIENT"
    message: str = "Azure could not be reached"
    source_type: str | None = "azure"


#: Failures that mean the request never got an answer from Azure. azure-core
#: wraps transport failures in ``ServiceRequestError`` (the request was not
#: sent: DNS, connection refused) and ``ServiceResponseError`` (the response
#: was lost: connection reset, read timeout); the builtins cover a socket error
#: or an ``asyncio`` deadline that reaches the client unwrapped.
#: ``socket.gaierror`` (a failed ``getaddrinfo``) is listed on its own: it is
#: an ``OSError`` but not a ``ConnectionError``. Neither
#: ``ClientAuthenticationError`` nor ``HttpResponseError`` is here: both
#: normally mean Azure answered (see :func:`_transport_failure`).
_AZURE_TRANSPORT_ERRORS: tuple[type[BaseException], ...] = (
    ServiceRequestError,
    ServiceResponseError,
    TimeoutError,
    ConnectionError,
    socket.gaierror,
)


def _transport_failure(exc: BaseException) -> BaseException | None:
    """Return the transport failure behind *exc*, or None if Azure answered.

    azure-identity's credentials do not let a transport failure out as itself:
    their ``wrap_exceptions`` decorator re-raises any exception that is not a
    ``ClientAuthenticationError`` as
    ``ClientAuthenticationError("Authentication failed: ...") from ex``, with
    no HTTP response. A rejection from Microsoft Entra ID (bad secret, unknown
    client) is raised directly, with no transport failure as its cause. So a
    ``ClientAuthenticationError`` with no response whose direct cause is a
    transport failure is that transport failure, not a credential problem.
    """
    if isinstance(exc, _AZURE_TRANSPORT_ERRORS):
        return exc
    if isinstance(exc, ClientAuthenticationError) and exc.response is None:
        cause = exc.__cause__
        if isinstance(cause, _AZURE_TRANSPORT_ERRORS):
            return cause
    return None


def _unreachable(transport: BaseException) -> AzureClientUnreachableError:
    """The typed, retryable error for a transport failure reaching Azure.

    *transport* is the transport failure itself, not azure-identity's
    ``ClientAuthenticationError`` wrapper around it: raise this ``from
    transport`` so a caller that walks ``__cause__`` meets the transport
    failure first and never an auth error. Carries only the class name as
    ``network_error``; the message can hold the tenant's token URL, so it
    stays on ``cause``.
    """
    return AzureClientUnreachableError(
        network_error=type(transport).__name__, cause=transport
    )


@dataclass(kw_only=True)
class AzureInputValidationError(InvalidInputError):
    """Azure operation received invalid input parameters."""

    code: ClassVar[str] = "INVALID_INPUT_AZURE_PARAMETERS"
    message: str = "Invalid Azure operation parameters"
    field: str | None = None


@deprecated(
    "application_sdk.clients.azure.azure_errors.AzureConnectionError is deprecated and will "
    "be removed in v4.0.0: nothing in the SDK raises it. To keep its wire code, "
    "raise an app-owned DependencyUnavailableError subclass that sets "
    'code = "DEPENDENCY_UNAVAILABLE_AZURE"; plain DependencyUnavailableError '
    "drops the Azure-specific code."
)
@dataclass(kw_only=True)
class AzureConnectionError(DependencyUnavailableError):
    """Azure service is unavailable."""

    code: ClassVar[str] = "DEPENDENCY_UNAVAILABLE_AZURE"
    message: str = "Azure service is unavailable"
    service: str | None = "azure"


@deprecated(
    "application_sdk.clients.azure.azure_errors.AzureServiceError is deprecated and will "
    "be removed in v4.0.0: nothing in the SDK raises it. To keep its wire code, "
    "raise an app-owned DependencyUnavailableError subclass that sets "
    'code = "DEPENDENCY_UNAVAILABLE_AZURE_SERVICE"; plain DependencyUnavailableError '
    "drops the Azure-specific code."
)
@dataclass(kw_only=True)
class AzureServiceError(DependencyUnavailableError):
    """Azure service returned an error."""

    code: ClassVar[str] = "DEPENDENCY_UNAVAILABLE_AZURE_SERVICE"
    message: str = "Azure service error"
    service: str | None = "azure"
