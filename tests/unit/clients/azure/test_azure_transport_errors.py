"""A transport failure reaching Azure is not a credential failure (FND-6193).

Drives a real ``ClientSecretCredential`` through a fake ``requests`` adapter,
so the exceptions are the ones azure-core and azure-identity actually raise:
azure-identity re-wraps every transport failure as
``ClientAuthenticationError(...) from <ServiceRequestError|ServiceResponseError>``.
No socket is opened. Every secret and id here is synthetic.
"""

from __future__ import annotations

import io
import socket
from collections.abc import Callable
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import msgspec
import pytest
import requests
import urllib3
from azure.core.exceptions import (
    ClientAuthenticationError,
    ServiceRequestError,
    ServiceResponseError,
)
from azure.core.pipeline.transport import RequestsTransport
from azure.identity import ClientSecretCredential
from requests.adapters import HTTPAdapter

from application_sdk.clients.azure.auth import AzureAuthProvider
from application_sdk.clients.azure.azure_errors import (
    AzureClientAuthError,
    AzureClientUnreachableError,
)
from application_sdk.clients.azure.client import AzureClient
from application_sdk.errors.categories import Audience, FailureCategory
from application_sdk.errors.leaves import SourceUnavailableError

_TENANT = "00000000-0000-0000-0000-000000000000"
_CLIENT = "11111111-1111-1111-1111-111111111111"
_SECRET = "synthetic-secret-not-real"


class _RaisingAdapter(HTTPAdapter):
    """Fails every request the way ``requests`` does on a dead network."""

    def __init__(self, exc: Exception) -> None:
        super().__init__()
        self._exc = exc

    def send(self, request: Any, **kwargs: Any) -> requests.Response:
        raise self._exc


class _RejectingEntra(HTTPAdapter):
    """Answers like Entra ID for a service principal with a wrong secret."""

    def send(self, request: Any, **kwargs: Any) -> requests.Response:
        if "openid-configuration" in request.url:
            base = f"https://login.microsoftonline.com/{_TENANT}"
            status, body = (
                200,
                {
                    "token_endpoint": f"{base}/oauth2/v2.0/token",
                    "authorization_endpoint": f"{base}/oauth2/v2.0/authorize",
                    "issuer": f"{base}/v2.0",
                },
            )
        else:
            status, body = (
                401,
                {
                    "error": "invalid_client",
                    "error_description": "AADSTS7000215: Invalid client secret provided.",
                },
            )
        raw = urllib3.HTTPResponse(
            body=io.BytesIO(msgspec.json.encode(body)),
            status=status,
            headers={"Content-Type": "application/json"},
            preload_content=False,
        )
        return self.build_response(request, raw)


def _credential(adapter: HTTPAdapter) -> ClientSecretCredential:
    session = requests.Session()
    session.mount("https://", adapter)
    return ClientSecretCredential(
        _TENANT,
        _CLIENT,
        _SECRET,
        transport=RequestsTransport(session=session, session_owner=False),
        retry_total=0,
        disable_instance_discovery=True,
    )


def _client_with(credential: Any) -> AzureClient:
    client = AzureClient(
        credentials={
            "tenant_id": _TENANT,
            "client_id": _CLIENT,
            "client_secret": _SECRET,
        }
    )
    client.auth_provider = MagicMock()
    client.auth_provider.create_credential = AsyncMock(return_value=credential)
    return client


# (requests exception, the azure-core class it becomes, label)
_TRANSPORT_FAILURES: list[tuple[Callable[[], Exception], type[Exception], str]] = [
    (
        lambda: requests.exceptions.ConnectionError(
            "Failed to resolve 'login.microsoftonline.com' "
            "([Errno 8] nodename nor servname provided, or not known)"
        ),
        ServiceRequestError,
        "dns",
    ),
    (
        lambda: requests.exceptions.ConnectionError(
            ConnectionResetError(104, "Connection reset by peer")
        ),
        ServiceRequestError,
        "reset",
    ),
    (
        lambda: requests.exceptions.ReadTimeout("Read timed out. (read timeout=1)"),
        ServiceResponseError,
        "read-timeout",
    ),
    (
        lambda: requests.exceptions.ConnectTimeout("Connection timed out"),
        ServiceRequestError,
        "connect-timeout",
    ),
]


def _assert_unreachable(err: BaseException, transport: type[Exception]) -> None:
    assert isinstance(err, AzureClientUnreachableError)
    assert isinstance(err, SourceUnavailableError)
    assert not isinstance(err, AzureClientAuthError)
    assert err.code == "SOURCE_UNAVAILABLE_AZURE_CLIENT"
    assert err.category is FailureCategory.SOURCE_UNAVAILABLE
    assert err.audience is Audience.USER
    assert err.effective_retryable is True
    # Chained from the transport failure itself, so a caller walking
    # ``__cause__`` never meets azure-identity's ClientAuthenticationError.
    assert isinstance(err.cause, transport)
    assert err.__cause__ is err.cause
    # azure-core raises a timeout as a subclass (ServiceResponseTimeoutError):
    # the recorded name is the class raised.
    assert err.network_error == type(err.cause).__name__
    assert _SECRET not in str(err)


@pytest.mark.parametrize(
    ("make_exc", "transport", "label"),
    _TRANSPORT_FAILURES,
    ids=[t[2] for t in _TRANSPORT_FAILURES],
)
class TestRealCredentialTransportFailure:
    async def test_load_raises_retryable_unreachable(
        self,
        make_exc: Callable[[], Exception],
        transport: type[Exception],
        label: str,
    ) -> None:
        client = _client_with(_credential(_RaisingAdapter(make_exc())))

        with pytest.raises(AzureClientUnreachableError) as ei:
            await client.load()

        _assert_unreachable(ei.value, transport)
        # azure-identity's ClientAuthenticationError wrapper, which made this
        # an auth error before, is not on the chain.
        chain = []
        e: BaseException | None = ei.value
        while e is not None:
            chain.append(e)
            e = e.__cause__
        assert not any(isinstance(c, ClientAuthenticationError) for c in chain)
        assert client._connection_health is False

    async def test_validate_credential_raises_instead_of_false(
        self,
        make_exc: Callable[[], Exception],
        transport: type[Exception],
        label: str,
    ) -> None:
        credential = _credential(_RaisingAdapter(make_exc()))

        with pytest.raises(AzureClientUnreachableError) as ei:
            await AzureAuthProvider().validate_credential(credential)

        _assert_unreachable(ei.value, transport)


class TestRealCredentialRejection:
    """Entra ID answered and said no: still the auth error, not retryable."""

    async def test_load_raises_auth_error(self) -> None:
        client = _client_with(_credential(_RejectingEntra()))

        with pytest.raises(AzureClientAuthError) as ei:
            await client.load()

        assert not isinstance(ei.value, AzureClientUnreachableError)
        assert ei.value.code == "AUTH_AZURE_CLIENT"
        assert ei.value.category is FailureCategory.AUTH
        assert ei.value.effective_retryable is False
        assert isinstance(ei.value.cause, ClientAuthenticationError)

    async def test_validate_credential_returns_false(self) -> None:
        credential = _credential(_RejectingEntra())

        assert await AzureAuthProvider().validate_credential(credential) is False


@pytest.mark.parametrize(
    "exc",
    [
        ServiceRequestError("name resolution failed"),
        ServiceResponseError("connection reset"),
        TimeoutError(),
        ConnectionResetError(104, "Connection reset by peer"),
        socket.gaierror(8, "nodename nor servname provided, or not known"),
    ],
    ids=[
        "service-request",
        "service-response",
        "timeout",
        "connection-reset",
        "dns-gaierror",
    ],
)
class TestUnwrappedTransportFailure:
    """A transport failure that reaches the client as itself, unwrapped."""

    async def test_from_get_token(self, exc: Exception) -> None:
        credential = MagicMock()
        credential.get_token.side_effect = exc

        with pytest.raises(AzureClientUnreachableError) as ei:
            await _client_with(credential).load()

        _assert_unreachable(ei.value, type(exc))
        # Not ``is``: on 3.11 asyncio re-creates a TimeoutError that crosses
        # the worker thread's future.
        assert type(ei.value.cause) is type(exc)

    async def test_from_credential_creation(self, exc: Exception) -> None:
        client = _client_with(None)
        client.auth_provider.create_credential = AsyncMock(side_effect=exc)

        with pytest.raises(AzureClientUnreachableError) as ei:
            await client.load()

        _assert_unreachable(ei.value, type(exc))

    async def test_validate_credential(self, exc: Exception) -> None:
        credential = MagicMock()
        credential.get_token.side_effect = exc

        with pytest.raises(AzureClientUnreachableError):
            await AzureAuthProvider().validate_credential(credential)


class TestAuthErrorWithNonTransportCause:
    """A ClientAuthenticationError chained from something else stays auth."""

    async def test_load(self) -> None:
        err = ClientAuthenticationError("Authentication failed: bad JSON")
        err.__cause__ = ValueError("bad JSON")
        credential = MagicMock()
        credential.get_token.side_effect = err

        with pytest.raises(AzureClientAuthError):
            await _client_with(credential).load()


class TestWrappedResolverError:
    """azure-identity's wrapper around a raw resolver error is not auth."""

    async def test_load(self) -> None:
        resolver = socket.gaierror(8, "nodename nor servname provided, or not known")
        err = ClientAuthenticationError(f"Authentication failed: {resolver}")
        err.__cause__ = resolver
        credential = MagicMock()
        credential.get_token.side_effect = err

        with pytest.raises(AzureClientUnreachableError) as ei:
            await _client_with(credential).load()

        _assert_unreachable(ei.value, socket.gaierror)
