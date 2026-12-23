"""Stamp an e2e image's build identity on every HTTP response (FND-6348).

A route e2e suite calls the app through the tenant ingress. CI installs the
build under test first, but a rollout still in flight, or a concurrent run on the
same pool tenant, can leave another pod answering. The header lets the suite
check each response against the build CI installed, on the same path its
requests take.

Pure ASGI rather than ``BaseHTTPMiddleware``: it only appends a header to the
response start message, so it adds no task or body buffering per request.
"""

from __future__ import annotations

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from application_sdk.common.build_identity import BUILD_ID_HEADER

__all__ = ["BuildIdentityHeaderMiddleware"]


class BuildIdentityHeaderMiddleware:
    """Add :data:`BUILD_ID_HEADER` with *build_id* to every HTTP response.

    Args:
        app: The ASGI app to wrap.
        build_id: The image's ``ATLAN_BUILD_ID`` stamp. The service adds this
            middleware only when it is non-empty.
    """

    def __init__(self, app: ASGIApp, *, build_id: str) -> None:
        self.app = app
        self._build_id = build_id

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_build_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)[BUILD_ID_HEADER] = self._build_id
            await send(message)

        await self.app(scope, receive, send_with_build_id)
