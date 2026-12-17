"""How BaseClient's HTTP helpers treat a redirect.

Both helpers return a 301, 302 or 303 to the caller as is by default. A GET
can opt in to following redirects. A POST follows only 307 and 308, which
resend it with its body: httpx turns a POST answered with 301, 302 or 303 into
a body-less GET, whose 200 the caller would read as the POST's answer.

Either helper follows a redirect only when it stays on the same host (any
port) and does not downgrade HTTPS to HTTP. httpx forwards every
header but ``Authorization`` to another host, and resends a 307 body there
even over plain HTTP, so any other redirect is returned unfollowed.
"""

import warnings
from typing import Any
from unittest.mock import patch

import httpx
import msgspec
import pytest

from application_sdk.clients import base as base_module
from application_sdk.clients.base import BaseClient


class _LoadedClient(BaseClient):
    async def load(self, **kwargs: Any) -> None:
        return None


class _Source:
    """A source that answers ``/old`` with a redirect to ``location``."""

    def __init__(self, status: int, location: str = "https://source.test/new") -> None:
        self.status = status
        self.location = location
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/old":
            return httpx.Response(self.status, headers={"Location": self.location})
        if request.url.path == "/loop":
            return httpx.Response(
                self.status, headers={"Location": "https://source.test/loop"}
            )
        return httpx.Response(
            200,
            json={
                "method": request.method,
                "body": request.content.decode(),
                "authorization": request.headers.get("authorization"),
            },
        )


def _client(source: _Source) -> _LoadedClient:
    client = _LoadedClient()
    client.http_retry_transport = httpx.MockTransport(source)
    return client


async def _post(client: BaseClient, url: str, **kwargs: Any) -> httpx.Response:
    return await client.execute_http_post_request(
        url, json_data={"grant": "x"}, raise_on_error=True, **kwargs
    )


@pytest.mark.asyncio
async def test_a_302_reaches_the_caller_from_both_helpers_by_default() -> None:
    source = _Source(302)
    async with _client(source) as client:
        got = await client.execute_http_get_request(
            "https://source.test/old", raise_on_error=True
        )
        posted = await _post(client, "https://source.test/old")

    assert got.status_code == 302
    assert posted.status_code == 302
    assert [(r.method, r.url.path) for r in source.requests] == [
        ("GET", "/old"),
        ("POST", "/old"),
    ]


@pytest.mark.asyncio
async def test_get_follows_a_redirect_when_asked() -> None:
    source = _Source(302)
    async with _client(source) as client:
        response = await client.execute_http_get_request(
            "https://source.test/old", raise_on_error=True, follow_redirects=True
        )

    assert response.status_code == 200
    assert response.json()["method"] == "GET"
    assert [r.status_code for r in response.history] == [302]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [301, 302, 303])
async def test_post_never_arrives_as_a_bodyless_get(status: int) -> None:
    source = _Source(status)
    with patch.object(base_module, "logger") as logger:
        async with _client(source) as client:
            response = await _post(
                client, "https://source.test/old", follow_redirects=True
            )

    assert response.status_code == status
    assert response.request.method == "POST"
    assert [r.method for r in source.requests] == ["POST"]
    logger.warning.assert_called_once()
    assert status in logger.warning.call_args.args


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [307, 308])
async def test_post_follows_a_redirect_that_keeps_the_body(status: int) -> None:
    source = _Source(status)
    async with _client(source) as client:
        response = await _post(client, "https://source.test/old")

    assert response.status_code == 200
    assert response.json()["method"] == "POST"
    assert msgspec.json.decode(response.json()["body"]) == {"grant": "x"}
    assert [r.status_code for r in response.history] == [status]


@pytest.mark.asyncio
async def test_post_returns_a_307_when_not_following() -> None:
    source = _Source(307)
    async with _client(source) as client:
        response = await _post(
            client, "https://source.test/old", follow_redirects=False
        )

    assert response.status_code == 307
    assert len(source.requests) == 1


@pytest.mark.asyncio
async def test_post_stops_at_a_302_after_a_307() -> None:
    source = _Source(307, location="https://source.test/moved")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/moved":
            source.requests.append(request)
            return httpx.Response(302, headers={"Location": "https://source.test/new"})
        return source(request)

    client = _LoadedClient()
    client.http_retry_transport = httpx.MockTransport(handler)
    async with client:
        response = await _post(client, "https://source.test/old")

    assert response.status_code == 302
    assert [r.status_code for r in response.history] == [307]
    assert [(r.method, r.url.path) for r in source.requests] == [
        ("POST", "/old"),
        ("POST", "/moved"),
    ]


@pytest.mark.asyncio
async def test_post_redirect_loop_raises_too_many_redirects() -> None:
    source = _Source(307)
    async with _client(source) as client:
        with pytest.raises(httpx.TooManyRedirects):
            await _post(client, "https://source.test/loop")

    # The first request plus httpx's default of 20 redirects.
    assert len(source.requests) == 21


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "location",
    [
        "https://elsewhere.test/collect",  # another host
        "https://other.source.test/new",  # a subdomain is another host
        "http://source.test/new",  # downgrade to plain HTTP
        "http://elsewhere.test/collect",  # both
    ],
)
async def test_post_body_and_headers_never_leave_the_host(location: str) -> None:
    source = _Source(307, location=location)
    client = _LoadedClient(http_headers={"X-Api-Key": "placeholder"})
    client.http_retry_transport = httpx.MockTransport(source)
    with patch.object(base_module, "logger") as logger:
        async with client:
            response = await _post(client, "https://source.test/old")

    assert response.status_code == 307
    assert [str(r.url) for r in source.requests] == ["https://source.test/old"]
    logger.warning.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "location",
    [
        "https://elsewhere.test/new",
        "http://source.test/new",
    ],
)
async def test_get_does_not_follow_off_host_even_when_asked(location: str) -> None:
    source = _Source(302, location=location)
    async with _client(source) as client:
        response = await client.execute_http_get_request(
            "https://source.test/old", raise_on_error=True, follow_redirects=True
        )

    assert response.status_code == 302
    assert len(source.requests) == 1


@pytest.mark.asyncio
async def test_http_to_http_is_followed_on_the_same_host_only() -> None:
    source = _Source(307, location="http://source.test/new")
    async with _client(source) as client:
        same = await _post(client, "http://source.test/old")
        source.location = "http://elsewhere.test/collect"
        other = await _post(client, "http://source.test/old")

    assert same.status_code == 200
    assert msgspec.json.decode(same.json()["body"]) == {"grant": "x"}
    assert other.status_code == 307
    assert [str(r.url) for r in source.requests] == [
        "http://source.test/old",
        "http://source.test/new",
        "http://source.test/old",
    ]


@pytest.mark.asyncio
async def test_both_helpers_follow_an_https_upgrade_on_the_same_host() -> None:
    source = _Source(308, location="https://source.test/new")
    async with _client(source) as client:
        got = await client.execute_http_get_request(
            "http://source.test/old", raise_on_error=True, follow_redirects=True
        )
        posted = await _post(
            client, "http://source.test/old", headers={"Authorization": "Bearer t"}
        )

    assert got.status_code == 200
    assert posted.status_code == 200
    assert msgspec.json.decode(posted.json()["body"]) == {"grant": "x"}
    assert posted.json()["authorization"] == "Bearer t"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("url", "location"),
    [
        ("https://source.test/old", "https://source.test:8443/new"),
        ("http://source.test:8080/old", "https://source.test:8443/new"),
        ("http://source.test/old", "http://source.test:8080/new"),
    ],
)
async def test_a_port_change_on_the_same_host_is_followed(
    url: str, location: str
) -> None:
    source = _Source(307, location=location)
    async with _client(source) as client:
        response = await _post(client, url)

    assert response.status_code == 200
    assert msgspec.json.decode(response.json()["body"]) == {"grant": "x"}
    assert str(source.requests[-1].url) == location


@pytest.mark.asyncio
async def test_a_chain_stops_at_the_first_hop_off_the_host() -> None:
    source = _Source(307, location="https://source.test/moved")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/moved":
            source.requests.append(request)
            return httpx.Response(
                307, headers={"Location": "https://elsewhere.test/collect"}
            )
        return source(request)

    client = _LoadedClient()
    client.http_retry_transport = httpx.MockTransport(handler)
    async with client:
        response = await _post(client, "https://source.test/old")

    assert response.status_code == 307
    assert [r.status_code for r in response.history] == [307]
    assert [str(r.url) for r in source.requests] == [
        "https://source.test/old",
        "https://source.test/moved",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method", ["execute_http_get_request", "execute_http_post_request"]
)
async def test_positional_arguments_after_url_are_deprecated(method: str) -> None:
    source = _Source(200)
    async with _client(source) as client:
        helper = getattr(client, method)
        with pytest.warns(DeprecationWarning, match="passed positionally"):
            await helper("https://source.test/new", None, raise_on_error=True)
        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            await helper("https://source.test/new", raise_on_error=True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method", ["execute_http_get_request", "execute_http_post_request"]
)
async def test_deprecation_warnings_name_the_caller(method: str) -> None:
    """The positional-use wrapper must not take the warnings' attribution."""
    source = _Source(200)
    async with _client(source) as client:
        helper = getattr(client, method)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            await helper("https://source.test/new", None)

    assert len(caught) == 2
    assert {w.filename for w in caught} == {__file__}
