"""The walk over the tenant's workflow list that finds other published workflows of an app on a connection."""

import httpx
import pytest

from application_sdk.common.published_workflows import other_published_workflows
from application_sdk.errors import DependencyUnavailableError

CONN = "default/example/123"
OTHER_CONN = "default/example/456"
APP = "example-miner"


def _workflow(slug, *, conn=CONN, app=APP, status="PUBLISHED"):
    return {
        "slug": slug,
        "status": status,
        "dag": {
            "extract": {
                "app_name": app,
                "inputs": {
                    "args": {"connection": {"attributes": {"qualifiedName": conn}}}
                },
            }
        },
    }


def _page(records, has_more=False):
    return {"data": records, "pagination_info": {"has_more": has_more}}


def _serve(pages, requested=None):
    """A client serving page ``N`` for ``?page=N``, recording each page asked for.

    ``pages`` is a list (index = page number) or a ``{page: body}`` mapping.
    """
    pages = dict(enumerate(pages)) if isinstance(pages, list) else pages

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        if requested is not None:
            requested.append(page)
        if page not in pages:
            raise AssertionError(f"page {page} should not be requested")
        return httpx.Response(200, json=pages[page])

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def _walk(pages, qn=CONN, **kwargs):
    async with _serve(pages) as client:
        return await other_published_workflows(qn, APP, client=client, **kwargs)


async def test_published_workflow_of_the_app_on_the_connection_matches():
    assert await _walk([_page([_workflow("wf-a")])]) == ["wf-a"]


async def test_another_app_on_the_same_connection_is_not_a_match():
    assert await _walk([_page([_workflow("wf-a", app="example-crawler")])]) == []


async def test_the_app_on_another_connection_is_not_a_match():
    assert await _walk([_page([_workflow("wf-a", conn=OTHER_CONN)])]) == []


async def test_an_unpublished_workflow_is_not_a_match():
    assert await _walk([_page([_workflow("wf-a", status="DRAFT")])]) == []


async def test_a_record_with_oddly_typed_fields_is_skipped():
    odd = [
        {"slug": "a", "status": "PUBLISHED", "dag": None},
        {"slug": "b", "status": "PUBLISHED", "dag": {"x": "not-a-dict"}},
        {"slug": "c", "status": "PUBLISHED", "dag": {"x": {"app_name": APP}}},
    ]
    assert await _walk([_page(odd + [_workflow("wf-a")])]) == ["wf-a"]


async def test_exclude_slug_leaves_the_caller_out():
    pages = [_page([_workflow("self"), _workflow("wf-a")])]
    assert await _walk(pages, exclude_slug="self") == ["wf-a"]


async def test_the_walk_stops_at_the_first_other_when_excluding():
    requested = []
    pages = {
        0: _page([_workflow("self")], has_more=True),
        1: _page([_workflow("wf-a")], has_more=True),
    }
    async with _serve(pages, requested) as client:
        found = await other_published_workflows(
            CONN, APP, exclude_slug="self", client=client
        )
    assert found == ["wf-a"]
    assert requested == [0, 1]


async def test_the_walk_stops_at_the_second_match_without_exclude():
    requested = []
    pages = {
        0: _page([_workflow("wf-a")], has_more=True),
        1: _page([_workflow("wf-b")], has_more=True),
    }
    async with _serve(pages, requested) as client:
        found = await other_published_workflows(CONN, APP, client=client)
    assert found == ["wf-a", "wf-b"]
    assert requested == [0, 1]


async def test_a_match_on_a_later_page_is_found():
    pages = [
        _page([_workflow("x", app="other")], has_more=True),
        _page([_workflow("wf-a")]),
    ]
    assert await _walk(pages) == ["wf-a"]


async def test_an_empty_page_ends_the_walk():
    pages = [_page([_workflow("wf-a")], has_more=True), _page([], has_more=True)]
    assert await _walk(pages) == ["wf-a"]


async def test_server_error_raises_a_retryable_error_not_an_empty_list():
    transport = httpx.MockTransport(lambda _r: httpx.Response(503))
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(DependencyUnavailableError) as exc:
            await other_published_workflows(CONN, APP, client=client)
    assert exc.value.effective_retryable
    assert "Could not list the tenant's workflows" in str(exc.value)


async def test_body_without_a_data_list_raises():
    transport = httpx.MockTransport(lambda _r: httpx.Response(200, json={"data": {}}))
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(DependencyUnavailableError):
            await other_published_workflows(CONN, APP, client=client)


async def test_an_engine_serving_the_same_page_twice_raises():
    page = _page([_workflow("x", app="other")], has_more=True)
    transport = httpx.MockTransport(lambda _r: httpx.Response(200, json=page))
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(DependencyUnavailableError):
            await other_published_workflows(CONN, APP, client=client)


@pytest.mark.parametrize("slug", [None, ""])
async def test_a_matching_record_without_a_slug_raises(slug):
    with pytest.raises(DependencyUnavailableError):
        await _walk([_page([_workflow(slug)])])


@pytest.mark.parametrize("has_more", [None, "yes"])
async def test_a_page_without_a_boolean_has_more_raises(has_more):
    with pytest.raises(DependencyUnavailableError):
        await _walk([_page([_workflow("wf-a")], has_more=has_more)])


async def test_an_empty_connection_makes_no_request():
    def refuse(_request):
        raise AssertionError("no request expected")

    async with httpx.AsyncClient(transport=httpx.MockTransport(refuse)) as client:
        assert await other_published_workflows("", APP, client=client) == []
