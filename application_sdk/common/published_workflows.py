"""Find the other published workflows of an app on one connection.

Two published workflows of the same app on one connection share that
connection's saved state and corrupt it when they save at the same time. The
tenant's automation engine (AE) is the only place that knows which workflows
exist, so an app that needs a single workflow per connection asks it.
"""

from __future__ import annotations

import itertools
from typing import Any

import httpx

from application_sdk.common._env import env_str
from application_sdk.errors import DependencyUnavailableError

__all__ = ["other_published_workflows"]

_AE_API_BASE_URL_ENV = "ATLAN_AE_API_BASE_URL"
_DEFAULT_AE_API_BASE_URL = (
    "http://automation-engine.automation-engine-app.svc.cluster.local:8000/api"
)


def _connection_qn(node: dict[str, Any]) -> object:
    args = ((node.get("inputs") or {}).get("args")) or {}
    return (((args.get("connection") or {}).get("attributes")) or {}).get(
        "qualifiedName"
    )


def _matches(record: object, qn: str, ae_app_name: str) -> bool:
    if not isinstance(record, dict) or record.get("status") != "PUBLISHED":
        return False
    dag = record.get("dag")
    if not isinstance(dag, dict):
        return False
    return any(
        isinstance(node, dict)
        and node.get("app_name") == ae_app_name
        and _connection_qn(node) == qn
        for node in dag.values()
    )


def _matching_slugs(
    records: list[Any], qn: str, ae_app_name: str, exclude_slug: str | None
) -> list[str]:
    slugs = []
    for record in records:
        if not _matches(record, qn, ae_app_name):
            continue
        slug = record.get("slug")
        # A matching record that cannot be named must not be skipped: it is
        # still a workflow on the connection.
        if not isinstance(slug, str) or not slug:
            raise ValueError("a matching workflow has no slug")
        if slug != exclude_slug:
            slugs.append(slug)
    return slugs


async def other_published_workflows(
    connection_qualified_name: str,
    ae_app_name: str,
    *,
    exclude_slug: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> list[str]:
    """Return slugs of published workflows of ``ae_app_name`` on the connection.

    ``ae_app_name`` is the automation engine's name for the app, which can
    differ from the SDK app name. ``exclude_slug`` leaves the caller's own
    workflow out. The walk stops once it has found enough to decide: one match
    when ``exclude_slug`` is given, two otherwise, so the list may be partial.

    Raises:
        DependencyUnavailableError: the list could not be read in full. A
            failed lookup is never reported as "no other workflows".
    """
    if not connection_qualified_name:
        return []
    url = (
        env_str(_AE_API_BASE_URL_ENV, _DEFAULT_AE_API_BASE_URL).rstrip("/")
        + "/v1/workflows"
    )
    limit = 1 if exclude_slug is not None else 2
    found: list[str] = []
    http = client or httpx.AsyncClient(timeout=30.0)
    try:
        previous: tuple[Any, ...] = ()
        # The AE list ignores every filter and serves 20 records a page, so the
        # only way to find a connection's workflows is to walk all of them.
        for page in itertools.count():
            resp = await http.get(url, params={"page": page})
            resp.raise_for_status()
            body = resp.json()
            records = body["data"]
            if not isinstance(records, list):
                raise ValueError("workflow list has no data list")
            if not records:
                break
            # An engine that ignores `page` serves the same records forever;
            # fail instead of walking without end.
            current = tuple(r.get("slug") for r in records if isinstance(r, dict))
            if current == previous:
                raise ValueError(f"workflow list repeated page {page - 1}")
            previous = current
            found += _matching_slugs(
                records, connection_qualified_name, ae_app_name, exclude_slug
            )
            has_more = body["pagination_info"]["has_more"]
            # A missing or null flag is not "no more pages"; stopping on it
            # would return a partial list as if it were complete.
            if not isinstance(has_more, bool):
                raise ValueError("workflow list has no has_more flag")
            if len(found) >= limit or not has_more:
                break
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise DependencyUnavailableError(
            message=f"Could not list the tenant's workflows: {exc}",
            service="automation-engine",
            target=url,
            cause=exc,
        ) from exc
    finally:
        if client is None:
            await http.aclose()
    return found
