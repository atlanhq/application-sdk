"""Throwaway probe for FND-5858. Never merged.

Measures, on one e2e tenant, whether the automation engine's workflow list
honours ``is_published``, ``include_system`` and ``page_size``, and times
``other_published_workflows``. Actions logs are public: this prints counts and
timings only, never a slug, a name, a qualified name or a host, and masks every
credential and the tenant host before any request.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from collections import Counter

import httpx

sys.path.insert(0, os.path.dirname(__file__))
from e2e_tenant_api import mint_oauth_token  # noqa: E402

_NO_SUCH_APP = "fnd-5858-probe-no-such-app"
_NO_SUCH_SLUG = "fnd-5858-probe-no-such-slug"


def _mask(value: str) -> None:
    if value:
        print(f"::add-mask::{value}", flush=True)


def _entry() -> dict[str, str]:
    matrix = json.loads(os.environ["E2E_TENANT_MATRIX_JSON"])
    entry = matrix[os.environ["E2E_CLOUD"]]
    for value in entry.values():
        _mask(str(value))
    return {k: str(v) for k, v in entry.items()}


class _ReMintAuth(httpx.Auth):
    """Bearer auth that mints a fresh token on a 401 (tokens last minutes)."""

    def __init__(self, base: str, client_id: str, client_secret: str) -> None:
        self._args = (base, client_id, client_secret)
        self.mints = 0
        self._token = self._mint()

    def _mint(self) -> str:
        token = mint_oauth_token(*self._args)
        _mask(token)
        self.mints += 1
        return token

    def auth_flow(self, request):
        request.headers["Authorization"] = f"Bearer {self._token}"
        response = yield request
        if response.status_code == 401:
            self._token = self._mint()
            request.headers["Authorization"] = f"Bearer {self._token}"
            yield request


async def _read_all(
    http: httpx.AsyncClient, url: str, params: dict[str, str]
) -> tuple[list[dict], list[int], float]:
    """Every record, every page's length, and the elapsed seconds."""
    records: list[dict] = []
    sizes: list[int] = []
    start = time.monotonic()
    for page in range(5_000):
        resp = await http.get(url, params={**params, "page": str(page)})
        resp.raise_for_status()
        body = resp.json()
        data = body.get("data") or []
        sizes.append(len(data))
        records.extend(data)
        has_more = (body.get("pagination_info") or {}).get("has_more")
        if not data or has_more is not True:
            break
    return records, sizes, time.monotonic() - start


def _summary(label: str, records: list[dict], sizes: list[int], secs: float) -> None:
    statuses = Counter(str(r.get("status")) for r in records)
    slugs = [r.get("slug") for r in records]
    print(
        f"[{label}] records={len(records)} distinct_slugs={len(set(slugs))} "
        f"pages={len(sizes)} max_page={max(sizes, default=0)} "
        f"first_page={sizes[0] if sizes else 0} secs={secs:.2f} "
        f"statuses={dict(statuses)}",
        flush=True,
    )


def _a_match(records: list[dict]) -> tuple[str, str, str] | None:
    """(connection qn, app name, slug) of some published record, or None."""
    for record in records:
        dag = record.get("dag")
        if not isinstance(dag, dict) or not record.get("slug"):
            continue
        for node in dag.values():
            if not isinstance(node, dict):
                continue
            app = node.get("app_name")
            conn = (((node.get("inputs") or {}).get("args") or {}).get("connection")) or {}
            qn = (conn.get("attributes") or {}).get("qualifiedName") if isinstance(conn, dict) else None
            if isinstance(app, str) and app and isinstance(qn, str) and qn:
                return qn, app, str(record["slug"])
    return None


async def _timed_walk(label: str, http: httpx.AsyncClient, qn: str, app: str, exclude: str | None) -> None:
    from application_sdk.common.published_workflows import other_published_workflows

    start = time.monotonic()
    try:
        r = await other_published_workflows(qn, app, exclude_slug=exclude, client=http)
    except Exception as exc:  # report the class only: messages may carry a host
        print(f"[{label}] error={type(exc).__name__} secs={time.monotonic() - start:.2f}", flush=True)
        return
    print(
        f"[{label}] secs={time.monotonic() - start:.2f} matches={len(r.slugs)} "
        f"has_overlap={r.has_overlap} self_seen={r.self_seen} "
        f"self_matched={r.self_matched} complete={r.complete} "
        f"pages_read={r.pages_read} passes={r.passes}",
        flush=True,
    )


async def main() -> None:
    entry = _entry()
    host = entry["tenant"].removeprefix("https://").removeprefix("http://").rstrip("/")
    base = f"https://{host}"
    _mask(host)
    _mask(base)
    auth = _ReMintAuth(base, entry["client_id"], entry["client_secret"])

    url = f"{base}/automation/api/v1/workflows"
    from application_sdk import constants

    constants.AE_WORKFLOWS_ENDPOINT = url
    async with httpx.AsyncClient(
        timeout=60.0, auth=auth
    ) as http:
        for label, params in (
            ("default page 0", {"page": "0"}),
            ("page_size=100 page 0", {"page": "0", "page_size": "100"}),
            ("filtered page 0", {"page": "0", "page_size": "100", "is_published": "true", "include_system": "true"}),
        ):
            t = time.monotonic()
            resp = await http.get(url, params=params)
            resp.raise_for_status()
            body = resp.json()
            info = body.get("pagination_info") or {}
            print(
                f"[{label}] records={len(body.get('data') or [])} total={info.get('total')} "
                f"has_more={info.get('has_more')} keys={sorted(info)} secs={time.monotonic() - t:.2f}",
                flush=True,
            )
        unfiltered, u_sizes, u_secs = await _read_all(
            http, url, {"include_system": "true", "page_size": "100"}
        )
        _summary("unfiltered system 100", unfiltered, u_sizes, u_secs)
        published, p_sizes, p_secs = await _read_all(
            http, url, {"is_published": "true", "include_system": "true", "page_size": "100"}
        )
        _summary("filtered", published, p_sizes, p_secs)

        status_by_slug = {r.get("slug"): r.get("status") for r in unfiltered}
        pub_slugs = {r.get("slug") for r in published}
        shown_as_draft = sum(1 for s in pub_slugs if s in status_by_slug and status_by_slug[s] != "PUBLISHED")
        missing_from_unfiltered = sum(1 for s in pub_slugs if s not in status_by_slug)
        published_unfiltered_not_in_filtered = sum(
            1 for s, st in status_by_slug.items() if st == "PUBLISHED" and s not in pub_slugs
        )
        print(
            f"[compare] published_shown_as_non_published_unfiltered={shown_as_draft} "
            f"published_absent_from_unfiltered={missing_from_unfiltered} "
            f"published_in_unfiltered_absent_from_filtered={published_unfiltered_not_in_filtered}",
            flush=True,
        )

        match = _a_match(published)
        print(f"[pick] found_a_published_app_on_a_connection={match is not None}", flush=True)
        if match is None:
            return
        qn, app, slug = match
        _mask(qn)
        _mask(app)
        _mask(slug)
        await _timed_walk("walk no-such-app full", http, qn, _NO_SUCH_APP, None)
        await _timed_walk("walk self excluded", http, qn, app, slug)
        await _timed_walk("walk unpublished self", http, qn, app, _NO_SUCH_SLUG)
    print(f"[auth] token_mints={auth.mints}", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
