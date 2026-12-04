import asyncio
import sys
import warnings
from typing import Any, Literal, overload

import httpx
from httpx import Headers
from httpx._types import (
    AuthTypes,
    HeaderTypes,
    QueryParamTypes,
    RequestData,
    RequestFiles,
)

from application_sdk import _deprecation
from application_sdk._logging import get_logger
from application_sdk._proxy import environment_proxies, proxy_for
from application_sdk.clients._interface import ClientInterface
from application_sdk.clients.http_errors import HttpClientSourceUnavailableError
from application_sdk.clients.sql_errors import AbstractClientLoadError
from application_sdk.clients.ssl_utils import get_ssl_context
from application_sdk.constants import (
    _HTTP_CONNECT_RETRIES,
    _HTTP_POOL_LIMITS,
    _HTTP_POOL_TIMEOUT_SECONDS,
)
from application_sdk.errors.http import classify_http_exception
from application_sdk.errors.leaves import SourceUnavailableError
from application_sdk.storage._positional import keyword_only_after

__all__ = [
    "BaseClient",
]


logger = get_logger(__name__)

#: Redirect statuses that resend the request with its method and body. httpx
#: turns a POST answered with 301, 302 or 303 into a GET with no body, so a
#: POST follows only these.
_BODY_PRESERVING_REDIRECTS = frozenset({307, 308})

#: Every redirect status httpx follows. A GET has no body to lose.
_ALL_REDIRECTS = frozenset({301, 302, 303, 307, 308})

_DEFAULT_PORTS = {"http": 80, "https": 443}


class _SharedTransport(httpx.AsyncBaseTransport):
    """Lends a long-lived transport to a short-lived ``httpx.AsyncClient``.

    Each request builds its own ``AsyncClient``, and ``AsyncClient.__aexit__``
    closes its transport. When that transport is the client's shared pool,
    the first request to finish closes the sockets every concurrent request
    is still reading from, and they fail with ``httpx.ReadError``. This
    wrapper forwards requests and ignores the per-call enter and close; the
    owning ``BaseClient`` enters the real transport once, before its first
    request, and ``BaseClient.close()`` exits it.
    """

    def __init__(self, transport: httpx.AsyncBaseTransport) -> None:
        self._transport = transport

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await self._transport.handle_async_request(request)

    async def __aenter__(self) -> "_SharedTransport":
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None

    async def aclose(self) -> None:
        return None


class _EnvProxyHTTPTransport(httpx.AsyncHTTPTransport):
    """``AsyncHTTPTransport`` that applies the environment's proxy settings.

    httpx only honors ``HTTP(S)_PROXY`` / ``ALL_PROXY`` / ``NO_PROXY`` when the
    client builds its own transport (``allow_env_proxies = trust_env and
    transport is None``). ``BaseClient`` always passes ``transport=``, so
    without this every request connects directly, and on hosts whose egress
    is proxy-only it times out with no HTTP response.

    The proxy is chosen per request URL: hosts matching ``NO_PROXY`` (and
    every request when no proxy is configured) go through this transport's
    own pool, others through a lazily created proxied transport built with
    the same keyword arguments (TLS context, pool limits, connect retries).
    Proxy settings are read once, at construction, as httpx does.
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._transport_kwargs = kwargs
        self._env_proxies = environment_proxies()
        self._proxied: dict[str, httpx.AsyncBaseTransport] = {}

    def _proxy_for(self, url: httpx.URL) -> str | None:
        if not url.host:
            return None
        return proxy_for(url.scheme, url.host, proxies=self._env_proxies)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        proxy = self._proxy_for(request.url)
        if proxy is None:
            return await super().handle_async_request(request)
        transport = self._proxied.get(proxy)
        if transport is None:
            transport = self._make_proxied_transport(proxy)
            self._proxied[proxy] = transport
        return await transport.handle_async_request(request)

    def _make_proxied_transport(self, proxy: str) -> httpx.AsyncBaseTransport:
        return httpx.AsyncHTTPTransport(**self._transport_kwargs, proxy=proxy)

    async def _close_proxied(self) -> BaseException | None:
        """Close every proxied pool, even when one close raises or is cancelled.

        The owning ``BaseClient`` drops its reference before closing, so a pool
        skipped here would never be closed. Returns the first failure for the
        caller to raise once the direct pool is closed too.
        """
        proxied, self._proxied = list(self._proxied.values()), {}
        first_error: BaseException | None = None
        for transport in proxied:
            try:
                await transport.aclose()
            except BaseException as exc:  # noqa: BLE001 — includes CancelledError; the first close error is returned to __aexit__, which re-raises it
                if first_error is None:
                    first_error = exc
        return first_error

    async def __aexit__(self, *args: Any) -> None:
        error = await self._close_proxied()
        try:
            await super().__aexit__(*args)
        finally:
            if error is not None:
                raise error

    async def aclose(self) -> None:
        error = await self._close_proxied()
        try:
            await super().aclose()
        finally:
            if error is not None:
                raise error


class BaseClient(ClientInterface):
    """
    Base client for non-SQL based applications.

    This class provides a base implementation for clients that need to connect
    to non-SQL data sources. It implements the ClientInterface and provides
    basic functionality that can be extended by subclasses.

    Attributes:
        credentials (Dict[str, Any]): Client credentials for authentication.
        http_headers (HeaderTypes): HTTP headers for all http requests made by this client. Supports dict, Headers object, or list of tuples.
        http_retry_transport (httpx.AsyncBaseTransport): HTTP transport for requests. Defaults to an
            httpx transport that retries connection setup up to 3 times and verifies TLS with
            ``get_ssl_context()``. Can be overridden in load() for custom retry behavior; a
            replacement transport owns TLS verification, so build it with
            ``verify=get_ssl_context()`` to keep trusting CAs from ``SSL_CERT_DIR``.

    Extending the Client:
        To customize retry behavior, subclasses can override the http_retry_transport
        in the load() method, similar to how http_headers is set:

        Example:
            >>> class MyClient(BaseClient):
            ...     async def load(self, **kwargs):
            ...         # Credentials come as load(credentials=...), else from the constructor
            ...         credentials = kwargs.get("credentials")
            ...         if credentials is None:
            ...             credentials = self.credentials
            ...         # Set up HTTP headers in load method for better modularity
            ...         # Can use dict, Headers object, or list of tuples
            ...         self.http_headers = {
            ...             "Authorization": f"Bearer {credentials.get('token')}",
            ...             "User-Agent": "MyApp/1.0"
            ...         }
            ...         # Optionally override retry transport with custom configuration
            ...         # For advanced retry logic with status code handling, use httpx-retries:
            ...         # import httpx
            ...         # from httpx_retries import Retry, RetryTransport
            ...         # from application_sdk.clients import get_ssl_context
            ...         # retry = Retry(total=5, backoff_factor=20)
            ...         # self.http_retry_transport = RetryTransport(
            ...         #     retry=retry,
            ...         #     transport=httpx.AsyncHTTPTransport(verify=get_ssl_context()),
            ...         # )  # replace transport with custom transport if needed

        Advanced Retry Configuration:
            For applications requiring advanced retry logic (e.g., status code-based retries,
            rate limiting, custom backoff strategies), consider using httpx-retries library:

            >>> class MyClient(BaseClient):
            ...     async def load(self, **kwargs):
            ...         credentials = kwargs.get("credentials")
            ...         if credentials is None:
            ...             credentials = self.credentials
            ...         # Set up headers
            ...         self.http_headers = {"Authorization": f"Bearer {credentials.get('token')}"}
            ...
            ...         # Install httpx-retries: pip install httpx-retries
            ...         import httpx
            ...         from httpx_retries import Retry, RetryTransport
            ...         from application_sdk.clients import get_ssl_context
            ...
            ...         # Configure retry for status codes and network errors
            ...         retry = Retry(
            ...             total=5,
            ...             backoff_factor=10,
            ...             status_forcelist=[429, 500, 502, 503, 504]
            ...         )
            ...         # The replacement transport owns TLS verification.
            ...         self.http_retry_transport = RetryTransport(
            ...             retry=retry,
            ...             transport=httpx.AsyncHTTPTransport(verify=get_ssl_context()),
            ...         )

        Header Management:
            The client supports a two-level header system using httpx Headers for merging headers:
            - Client-level headers: Set in the load() method and used for all requests
            - Method-level headers: Passed to individual methods and override/add to client headers

            Example:
                >>> client = MyClient()
                >>> await client.load(credentials={"token": "initial_token"})
                >>> # This request will use: {"Authorization": "Bearer initial_token", "User-Agent": "MyApp/1.0", "Content-Type": "application/json"}
                >>> response = await client.execute_http_post_request(
                ...     url="https://api.example.com/data",
                ...     headers={"Content-Type": "application/json"}
                ... )
    """

    def __init__(
        self,
        credentials: dict[str, Any] | None = None,
        http_headers: HeaderTypes | None = None,
    ):
        """
        Initialize the base client.

        Args:
            credentials (dict[str, Any], optional): Client credentials for authentication. Defaults to a new empty dict.
            http_headers (HeaderTypes, optional): HTTP headers for all requests. Defaults to a new empty dict.
        """
        # A fresh dict per instance: a `{}` default is one object shared by
        # every client built without the argument, so a subclass that sets
        # `self.http_headers["Authorization"]` in place would hand that token
        # to all of them.
        self.credentials = credentials if credentials is not None else {}
        self.http_headers = http_headers if http_headers is not None else {}

        # Pool limits prevent CLOSE_WAIT zombie socket accumulation (see
        # BLDX-1153). httpcore retries only connection setup (ConnectError,
        # ConnectTimeout), before any request bytes are sent, so the retries
        # are safe for POST.
        # TLS verification lives on the transport: httpx ignores
        # ``AsyncClient(verify=...)`` whenever ``transport=`` is also passed,
        # so the SDK context (default CAs plus SSL_CERT_DIR) must be set here.
        # Passing ``transport=`` also disables httpx's env-proxy handling, so
        # the default transport applies HTTP(S)_PROXY / NO_PROXY itself.
        self.http_retry_transport: httpx.AsyncBaseTransport = _EnvProxyHTTPTransport(
            verify=get_ssl_context(),
            limits=_HTTP_POOL_LIMITS,
            retries=_HTTP_CONNECT_RETRIES,
        )
        # The transport entered by the first request and not yet exited by
        # close(). While set, its connection pool may hold sockets.
        self._entered_transport: httpx.AsyncBaseTransport | None = None
        self._enter_lock = asyncio.Lock()

    def __del__(self) -> None:
        """Warn when a client that made requests is collected unclosed.

        Guarded against interpreter teardown, when module globals such as
        ``warnings`` may already be cleared: the warning is best-effort and an
        exception from a finalizer can only surface as an unraisable error.
        """
        try:
            if getattr(self, "_entered_transport", None) is not None:
                warnings.warn(
                    f"{type(self).__name__} was not closed; its connection pool "
                    "may still hold sockets. Use 'async with' or call close(), "
                    "and call super().close() from a close() override.",
                    ResourceWarning,
                    source=self,
                    stacklevel=2,
                )
        except Exception:  # noqa: S110, BLE001 — teardown-only; see docstring
            pass

    async def _borrow_transport(self) -> _SharedTransport:
        """Enter ``http_retry_transport`` once, then lend it to a per-call client.

        A per-call ``AsyncClient`` used to enter and exit the transport on
        every request. The transport is now shared, so it is entered once here
        (again if ``load()`` swapped it) and exited by ``close()``.
        """
        transport = self.http_retry_transport
        if self._entered_transport is not transport:
            async with self._enter_lock:
                if self._entered_transport is not transport:
                    await transport.__aenter__()
                    self._entered_transport = transport
        return _SharedTransport(transport)

    async def load(self, **kwargs: Any) -> None:
        """
        Initialize the client with credentials and necessary attributes for the client to work.

        This method should be implemented by subclasses to:
        - Set up authentication headers in self.http_headers in case of http requestss
        - Initialize any required client state
        - Handle credential processing
        - Optionally override self.http_retry_transport for custom retry behavior

        For advanced retry logic (status code-based retries, rate limiting, custom backoff),
        consider using httpx-retries library and overriding http_retry_transport:

        Example:
            >>> async def load(self, **kwargs):
            ...     credentials = kwargs.get("credentials")
            ...     if credentials is None:
            ...         credentials = self.credentials
            ...     # Set up headers
            ...     self.http_headers = {"Authorization": f"Bearer {credentials.get('token')}"}
            ...
            ...     # For advanced retry logic, install httpx-retries: pip install httpx-retries
            ...     import httpx
            ...     from httpx_retries import Retry, RetryTransport
            ...     from application_sdk.clients import get_ssl_context
            ...     retry = Retry(total=5, backoff_factor=10, status_forcelist=[429, 500, 502, 503, 504])
            ...     # The replacement transport owns TLS verification.
            ...     self.http_retry_transport = RetryTransport(
            ...         retry=retry,
            ...         transport=httpx.AsyncHTTPTransport(verify=get_ssl_context()),
            ...     )

        Callers pass ``load(credentials=...)``, the one argument
        :meth:`ClientInterface.load` names; read it as ``kwargs.get("credentials")``
        and fall back to ``self.credentials`` (the constructor's value) only
        when it is ``None``, so an explicit empty dict is kept. The
        signature stays ``**kwargs`` until v4.0.0, when it becomes
        ``load(self, credentials=None)``: narrowing it now would make every
        override written as ``load(self, **kwargs)`` fail a type check.

        Args:
            **kwargs: ``credentials`` (a dict, or ``None`` for the constructor's
                value). Any other keyword is deprecated and will be rejected
                from v4.0.0; pass settings inside ``credentials`` or to the
                constructor instead.

        Raises:
            AbstractClientLoadError: If the subclass does not implement this method.
        """

        raise AbstractClientLoadError()

    async def close(self, *args: Any, **kwargs: Any) -> None:
        """Release the HTTP transport and its connection pool.

        Requests borrow ``http_retry_transport`` without closing it, so that
        concurrent requests on one client do not tear down each other's
        connections. Call this once the client is no longer needed, or use
        the client as an async context manager (``async with``), which calls it
        on exit. A subclass that overrides ``close()`` must call
        ``super().close()``, or the connection pool stays open.
        """
        entered, self._entered_transport = self._entered_transport, None
        if entered is not None:
            await entered.__aexit__(None, None, None)
        if entered is not self.http_retry_transport:
            await self.http_retry_transport.aclose()

    @overload
    async def execute_http_get_request(
        self,
        url: str,
        headers: HeaderTypes | None = None,
        params: QueryParamTypes | None = None,
        auth: AuthTypes | None = None,
        timeout: int = 10,
        *,
        raise_on_error: Literal[True],
        follow_redirects: bool = False,
    ) -> httpx.Response: ...

    @overload
    async def execute_http_get_request(
        self,
        url: str,
        headers: HeaderTypes | None = None,
        params: QueryParamTypes | None = None,
        auth: AuthTypes | None = None,
        timeout: int = 10,
        *,
        raise_on_error: bool | None = None,
        follow_redirects: bool = False,
    ) -> httpx.Response | None: ...

    @keyword_only_after("url")
    async def execute_http_get_request(
        self,
        url: str,
        headers: HeaderTypes | None = None,
        params: QueryParamTypes | None = None,
        auth: AuthTypes | None = None,
        timeout: int = 10,
        *,
        raise_on_error: bool | None = None,
        follow_redirects: bool = False,
    ) -> httpx.Response | None:
        """
        Perform an HTTP GET request using the configured transport.

        The default transport retries connection setup (connect errors and
        connect timeouts) up to 3 times. It does not retry read errors, read
        timeouts or HTTP status codes, and any response, including 4xx and
        5xx, is returned as is. For status code-based retries (429, 500,
        etc.), override http_retry_transport in load(), for example with the
        httpx-retries library.

        Redirects: by default a 3xx response is returned as is, the same way
        :meth:`execute_http_post_request` returns a 301, 302 or 303. With
        ``follow_redirects=True`` a redirect is followed only when it stays
        on HTTPS at the same origin (scheme, host and port), or upgrades
        ``http://host`` to ``https://host`` on the default ports. Any other
        redirect, including one to another host or down to ``http://``, is
        returned as is and a warning is logged, so the request's headers never
        reach a host the caller did not name.

        Every parameter after ``url`` becomes keyword-only in v4.0.0; passing
        one positionally emits a ``DeprecationWarning``.

        Args:
            url (str): The URL to make the GET request to
            headers (Optional[HeaderTypes]): HTTP headers to include in the request. Supports dict, Headers object, or list of tuples. These headers will override/add to any client-level headers set in the load() method.
            params (Optional[QueryParamTypes]): Query parameters to include in the request. Supports dict, list of tuples, or string.
            auth (Optional[AuthTypes]): Authentication to use for the request. Supports BasicAuth, DigestAuth, custom auth classes, or tuples for basic auth.
            timeout (int): Request timeout in seconds. Defaults to 10.
            raise_on_error (Optional[bool]): When True, a request the source
                did not answer (network failure, timeout, dropped connection)
                raises HttpClientSourceUnavailableError, and any other exception,
                including httpx.PoolTimeout, propagates unchanged.
                When False, every exception is logged and None is returned.
                Leaving it unset behaves like False and emits a
                DeprecationWarning: the default becomes True in v4.0.
            follow_redirects (bool): Whether to follow a same-origin HTTPS
                redirect or an HTTPS upgrade (see Redirects above). Defaults
                to False, which returns every 3xx response to the caller.

        Returns:
            Optional[httpx.Response]: The HTTP response. None if the request
            failed and raise_on_error is not True.

        Raises:
            HttpClientSourceUnavailableError: A SourceUnavailableError, if
                raise_on_error is True and the source did not answer. The
                httpx error is carried as ``cause``.

        Example:
            >>> # Using Basic Authentication
            >>> from httpx import BasicAuth
            >>> response = await client.execute_http_get_request(
            ...     url="https://api.example.com/data",
            ...     auth=BasicAuth("username", "password"),
            ...     params={"limit": 100},
            ...     raise_on_error=True,
            ... )
            >>>
            >>> # Using tuple for basic auth (username, password)
            >>> response = await client.execute_http_get_request(
            ...     url="https://api.example.com/data",
            ...     auth=("username", "password"),
            ...     params={"limit": 100},
            ...     raise_on_error=True,
            ... )
            >>>
            >>> # Using custom headers for Bearer token
            >>> response = await client.execute_http_get_request(
            ...     url="https://api.example.com/data",
            ...     headers={"Authorization": "Bearer token"},
            ...     params={"limit": 100},
            ...     raise_on_error=True,
            ... )
        """
        _warn_if_raise_on_error_unset("execute_http_get_request", raise_on_error)
        transport = await self._borrow_transport()
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, pool=_HTTP_POOL_TIMEOUT_SECONDS),
            transport=transport,
        ) as client:
            merged_headers = Headers(self.http_headers)
            if headers:
                merged_headers.update(headers)

            try:
                response = await client.get(
                    url,
                    headers=merged_headers,
                    params=params,
                    auth=auth if auth is not None else httpx.USE_CLIENT_DEFAULT,
                    follow_redirects=False,
                )
                if follow_redirects:
                    response = await _follow_safe_redirects(
                        client, response, _ALL_REDIRECTS
                    )
                return response
            except Exception as exc:  # noqa: BLE001 — _request_failed logs with exc_info or raises typed
                # conformance: ignore[E007] deprecated None-on-failure contract until v4.0
                return _request_failed("GET", url, exc, raise_on_error)

    @overload
    async def execute_http_post_request(
        self,
        url: str,
        data: RequestData | None = None,
        json_data: Any | None = None,
        content: bytes | None = None,
        files: RequestFiles | None = None,
        headers: HeaderTypes | None = None,
        params: QueryParamTypes | None = None,
        cookies: dict[str, str] | None = None,
        auth: AuthTypes | None = None,
        follow_redirects: bool = True,
        timeout: int = 30,
        *,
        raise_on_error: Literal[True],
    ) -> httpx.Response: ...

    @overload
    async def execute_http_post_request(
        self,
        url: str,
        data: RequestData | None = None,
        json_data: Any | None = None,
        content: bytes | None = None,
        files: RequestFiles | None = None,
        headers: HeaderTypes | None = None,
        params: QueryParamTypes | None = None,
        cookies: dict[str, str] | None = None,
        auth: AuthTypes | None = None,
        follow_redirects: bool = True,
        timeout: int = 30,
        *,
        raise_on_error: bool | None = None,
    ) -> httpx.Response | None: ...

    @keyword_only_after("url")
    async def execute_http_post_request(
        self,
        url: str,
        data: RequestData | None = None,
        json_data: Any | None = None,
        content: bytes | None = None,
        files: RequestFiles | None = None,
        headers: HeaderTypes | None = None,
        params: QueryParamTypes | None = None,
        cookies: dict[str, str] | None = None,
        auth: AuthTypes | None = None,
        follow_redirects: bool = True,
        timeout: int = 30,
        *,
        raise_on_error: bool | None = None,
    ) -> httpx.Response | None:
        """
        Perform an HTTP POST request using the configured transport.

        The default transport retries connection setup (connect errors and
        connect timeouts) up to 3 times; no request bytes have been sent at
        that point, so the retry is safe for POST. It does not retry read
        errors, read timeouts or HTTP status codes, and any response,
        including 4xx and 5xx, is returned as is. For status code-based
        retries (429, 500, etc.), override http_retry_transport in load(),
        for example with the httpx-retries library.

        Redirects: with ``follow_redirects=True`` (the default) only a 307 or
        308 is followed, because those resend the POST with its body. A 301,
        302 or 303 would arrive as a GET without the body, so it is not
        followed: the 3xx response is returned as is, the same way
        :meth:`execute_http_get_request` returns it by default, and a warning
        is logged. A 307 or 308 is followed only when it stays on HTTPS at the
        same origin (scheme, host and port), or upgrades ``http://host`` to
        ``https://host`` on the default ports; one to another host or down to
        ``http://`` is returned as is with a warning, so the body and headers
        never reach a host the caller did not name.
        ``follow_redirects=False`` returns every 3xx response.

        Every parameter after ``url`` becomes keyword-only in v4.0.0; passing
        one positionally emits a ``DeprecationWarning``.

        Args:
            url (str): The URL to make the POST request to
            data (Optional[RequestData]): Form data to send in the request body. Supports dict, list of tuples, or other httpx-compatible formats.
            json_data (Optional[Any]): JSON data to send in the request body. Any JSON-serializable object.
            content (Optional[bytes]): Raw binary content to send in the request body
            files (Optional[RequestFiles]): Files to upload in the request body. Supports various file formats and tuples.
            headers (Optional[HeaderTypes]): HTTP headers to include in the request. Supports dict, Headers object, or list of tuples. These headers will override/add to any client-level headers set in the load() method.
            params (Optional[QueryParamTypes]): Query parameters to include in the request. Supports dict, list of tuples, or string.
            cookies (Optional[Dict[str, str]]): Cookies to include in the request
            auth (Optional[AuthTypes]): Authentication to use for the request. Supports BasicAuth, DigestAuth, custom auth classes, or tuples for basic auth.
            follow_redirects (bool): Whether to follow a 307 or 308 redirect
                that stays at the same HTTPS origin or upgrades to HTTPS (see
                Redirects above). Defaults to True. A 301, 302 or 303 is never
                followed.
            timeout (int): Request timeout in seconds. Defaults to 30.
            raise_on_error (Optional[bool]): When True, a request the source
                did not answer (network failure, timeout, dropped connection)
                raises HttpClientSourceUnavailableError, and any other exception,
                including httpx.PoolTimeout, propagates unchanged.
                When False, every exception is logged and None is returned.
                Leaving it unset behaves like False and emits a
                DeprecationWarning: the default becomes True in v4.0.

        Returns:
            Optional[httpx.Response]: The HTTP response. None if the request
            failed and raise_on_error is not True.

        Raises:
            HttpClientSourceUnavailableError: A SourceUnavailableError, if
                raise_on_error is True and the source did not answer. The
                httpx error is carried as ``cause``.

        Example:
            >>> # Basic JSON POST request with authentication
            >>> from httpx import BasicAuth
            >>> response = await client.execute_http_post_request(
            ...     url="https://api.example.com/data",
            ...     json_data={"name": "test", "value": 123},
            ...     headers={"Content-Type": "application/json"},
            ...     auth=BasicAuth("username", "password"),
            ...     raise_on_error=True,
            ... )
            >>>
            >>> # File upload with basic auth tuple
            >>> with open("file.txt", "rb") as f:
            ...     response = await client.execute_http_post_request(
            ...         url="https://api.example.com/upload",
            ...         data={"description": "My file"},
            ...         files={"file": ("file.txt", f.read(), "text/plain")},
            ...         auth=("username", "password"),
            ...         raise_on_error=True,
            ... )
        """
        _warn_if_raise_on_error_unset("execute_http_post_request", raise_on_error)
        transport = await self._borrow_transport()
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, pool=_HTTP_POOL_TIMEOUT_SECONDS),
            transport=transport,
        ) as client:
            merged_headers = Headers(self.http_headers)
            if headers:
                merged_headers.update(headers)

            try:
                response = await client.post(
                    url,
                    data=data,
                    json=json_data,
                    content=content,
                    files=files,
                    headers=merged_headers,
                    params=params,
                    cookies=cookies,
                    auth=auth if auth is not None else httpx.USE_CLIENT_DEFAULT,
                    follow_redirects=False,
                )
                if follow_redirects:
                    response = await _follow_safe_redirects(
                        client, response, _BODY_PRESERVING_REDIRECTS
                    )
                return response
            except Exception as exc:  # noqa: BLE001 — _request_failed logs with exc_info or raises typed
                # conformance: ignore[E007] deprecated None-on-failure contract until v4.0
                return _request_failed("POST", url, exc, raise_on_error)


def _port(url: httpx.URL) -> int | None:
    return url.port if url.port is not None else _DEFAULT_PORTS.get(url.scheme)


def _redirect_refusal(source: httpx.URL, target: httpx.URL) -> str | None:
    """Why a redirect from *source* to *target* must not be followed, or ``None``.

    Allowed: HTTPS to HTTPS at the same origin, and the plain upgrade of
    ``http://host`` (port 80) to ``https://host`` (port 443). httpx forwards
    every header but ``Authorization`` to a redirect target on another host,
    and resends a 307 or 308 body there, even over plain HTTP; so a redirect
    to another origin, or down to (or within) ``http://``, is refused.
    """
    if target.scheme != "https":
        return "the target is not HTTPS"
    if source.scheme == "https":
        if source.host == target.host and _port(source) == _port(target):
            return None
        return "the target is another origin"
    if (
        source.scheme == "http"
        and source.host == target.host
        and _port(source) == 80
        and _port(target) == 443
    ):
        return None
    return "the target is another origin"


async def _follow_safe_redirects(
    client: httpx.AsyncClient,
    response: httpx.Response,
    statuses: frozenset[int],
) -> httpx.Response:
    """Follow the redirects of a request sent with ``follow_redirects=False``.

    A hop is followed only when its status is in *statuses* and
    :func:`_redirect_refusal` allows its target. httpx builds
    ``response.next_request`` as it would when following itself, so the
    method, body and headers are what httpx would send. The first hop that is
    not followed is returned with a warning naming why.

    Raises:
        httpx.TooManyRedirects: The chain is longer than ``client.max_redirects``,
            as when httpx follows.
    """
    history: list[httpx.Response] = []
    refusal: str | None = None
    while (next_request := response.next_request) is not None:
        if response.status_code not in statuses:
            refusal = "it would resend the request as a GET without its body"
            break
        refusal = _redirect_refusal(response.request.url, next_request.url)
        if refusal is not None:
            break
        if len(history) >= client.max_redirects:
            raise httpx.TooManyRedirects(
                "Exceeded maximum allowed redirects.", request=next_request
            )
        history.append(response)
        response = await client.send(next_request, follow_redirects=False)
        response.history = list(history)
    if refusal is not None and next_request is not None:
        logger.warning(
            "%s to %s answered %d with a redirect to %s that was not followed: %s",
            response.request.method,
            _endpoint(str(response.request.url)),
            response.status_code,
            _endpoint(str(next_request.url)),
            refusal,
        )
    return response


def _warn_if_raise_on_error_unset(
    method_name: str, raise_on_error: bool | None
) -> None:
    """Warn a caller still relying on the deprecated ``None``-on-failure default."""
    if raise_on_error is None:
        _deprecation.warn_deprecated(
            f"BaseClient.{method_name} without raise_on_error",
            "raise_on_error=True, which raises SourceUnavailableError when a "
            "request fails (or raise_on_error=False to keep None)",
            "4.0.0",
            note="it returns None when a request fails; the None default goes "
            "and raise_on_error=True becomes the default",
            stacklevel=_helper_caller_stacklevel(),
        )


#: The file that defines ``keyword_only_after``'s wrappers.
_POSITIONAL_WRAPPER_FILE = keyword_only_after.__code__.co_filename


def _helper_caller_stacklevel() -> int:
    """The ``stacklevel`` that points a warning at the HTTP helper's caller.

    Counted from :func:`_warn_if_raise_on_error_unset`, the helper's caller is
    three frames up. On Python 3.11 :func:`keyword_only_after` wraps the
    helper in a coroutine of its own, so its frame sits between the two and is
    skipped; otherwise the warning would name an SDK file, not the caller.
    """
    stacklevel = 3
    # 0 is this function, 1 the warner, 2 the helper, 3 its caller.
    frame = sys._getframe(3)
    while frame is not None and frame.f_code.co_filename == _POSITIONAL_WRAPPER_FILE:
        stacklevel += 1
        frame = frame.f_back
    return stacklevel


def _endpoint(url: str) -> str:
    """The request URL's scheme, host and port only.

    Userinfo, query and fragment can carry secrets, and so can a path segment
    (``/keys/<token>/``), which no redaction pattern recognises. Every failure
    this names got no response from the source, so the host is what locates
    it; the caller's own frames say which call it was.
    """
    try:
        parsed = httpx.URL(url)
        if not parsed.host:
            return "<invalid url>"
        return str(httpx.URL(scheme=parsed.scheme, host=parsed.host, port=parsed.port))
    except httpx.InvalidURL:
        # No exc_info and no URL: the unparsed URL may hold a credential.
        logger.debug("Request URL could not be parsed; logged as <invalid url>")
        return "<invalid url>"


def _request_failed(
    method: str, url: str, exc: Exception, raise_on_error: bool | None
) -> None:
    """Handle an exception from an HTTP helper request.

    With ``raise_on_error``, a failure that :func:`classify_http_exception`
    attributes to the source (a network failure, a timeout, a dropped
    connection) becomes :class:`HttpClientSourceUnavailableError`; anything else,
    including ``httpx.PoolTimeout``, an unsupported scheme and a redirect
    loop, is re-raised unchanged. Without it, the exception is logged and the
    helper returns ``None``.

    The log carries the full traceback through ``exc_info``. The logger
    redacts URL userinfo, query and fragment values in it, in the message,
    the chained causes and the source lines, before anything leaves.
    """
    endpoint = _endpoint(url)
    if raise_on_error:
        if classify_http_exception(exc) is SourceUnavailableError:
            network_error = type(exc).__name__
            raise HttpClientSourceUnavailableError(
                message=f"HTTP {method} {endpoint} failed: {network_error}",
                endpoint=endpoint,
                network_error=network_error,
                cause=exc,
            ) from exc
        raise exc
    logger.error("Request failed for %s %s", method, endpoint, exc_info=exc)
    return None
