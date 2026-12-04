"""One Automation Engine HTTP answer, as :meth:`AEClient._request` returns it."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

__all__ = ["AEResponse", "parse_http_date"]


@dataclass(frozen=True, slots=True)
class AEResponse:
    """What AE answered: the status, the body and the server's clock.

    A 4xx/5xx is a real answer, not a failure, so it is an ``AEResponse`` too.
    Only a transport failure raises.
    """

    status: int
    """The HTTP status code."""

    body: dict[str, Any] | str
    """The parsed JSON body, or the raw text when the body is not JSON."""

    server_time: datetime | None = None
    """The response's ``Date`` header, in UTC, to the second: the server side's
    clock when it answered. On a tenant's public host the header arrives through
    Cloudflare. ``None`` when the header is absent or unparseable. A caller
    comparing against timestamps AE wrote (a run's ``created_at``) uses this
    instead of the runner's clock, whose offset nothing bounds."""


def parse_http_date(raw: str | None) -> datetime | None:
    """An RFC 9110 ``Date`` header value as an aware UTC datetime.

    Args:
        raw: The header value, or ``None`` when the response had none.

    Returns:
        The instant, or ``None`` when *raw* is absent or not a valid HTTP date.
    """
    if not raw:
        return None
    try:
        parsed = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)
