"""The walk over the tenant's workflow list that finds other published workflows of an app on a connection."""

import traceback

import httpx
import pytest

from application_sdk import constants
from application_sdk.common import published_workflows
from application_sdk.common.backoff import Backoff, Jitter
from application_sdk.common.published_workflows import (
    OtherPublishedWorkflows,
    WorkflowListContractError,
    WorkflowListInputError,
    WorkflowListUnavailableError,
    other_published_workflows,
)
from application_sdk.errors import DependencyUnavailableError
from application_sdk.errors.categories import Audience

CONN = "default/example/123"
OTHER_CONN = "default/example/456"
APP = "example-miner"


@pytest.fixture(autouse=True)
def _no_backoff_wait(monkeypatch):
    # Same retry count as production, no waiting between attempts.
    monkeypatch.setattr(
        published_workflows,
        "_PAGE_BACKOFF",
        Backoff(steps=(0.0, 0.0, 0.0), jitter=Jitter.NONE, max_attempts=4),
    )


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


def _filler(n, prefix="x"):
    return [_workflow(f"{prefix}{i}", app="other") for i in range(n)]


def _page(records, has_more=False):
    return {"data": records, "pagination_info": {"has_more": has_more}}


def _serve(pages, requested=None):
    """A client serving page ``N`` for ``?page=N``, recording each page asked for.

    ``pages`` is a list (index = page number) or a ``{page: body}`` mapping. A
    body that is an ``httpx.Response`` is served as is.
    """
    pages = dict(enumerate(pages)) if isinstance(pages, list) else pages

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        if requested is not None:
            requested.append(page)
        if page not in pages:
            raise AssertionError(f"page {page} should not be requested")
        body = pages[page]
        return (
            body if isinstance(body, httpx.Response) else httpx.Response(200, json=body)
        )

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def _walk(pages, qn=CONN, **kwargs) -> OtherPublishedWorkflows:
    async with _serve(pages) as client:
        return await other_published_workflows(qn, APP, client=client, **kwargs)


async def _walk_handler(handler, **kwargs) -> OtherPublishedWorkflows:
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        return await other_published_workflows(CONN, APP, client=client, **kwargs)


# --- matching ---------------------------------------------------------------


async def test_published_workflow_of_the_app_on_the_connection_matches():
    result = await _walk([_page([_workflow("wf-a")])])
    assert result.slugs == ("wf-a",)
    assert result.complete
    # One match without exclude_slug is not an overlap, so a second read
    # confirms the list did not change.
    assert result.passes == 2
    assert result.pages_read == 2
    assert result.workflows_seen == 1


async def test_another_app_on_the_same_connection_is_not_a_match():
    result = await _walk([_page([_workflow("wf-a", app="example-crawler")])])
    assert result.slugs == ()
    assert not result.has_overlap


async def test_the_app_on_another_connection_is_not_a_match():
    assert (await _walk([_page([_workflow("wf-a", conn=OTHER_CONN)])])).slugs == ()


@pytest.mark.parametrize("status", ["DRAFT", None, "published"])
async def test_a_record_the_published_filter_should_have_dropped_fails_closed(status):
    # An engine that ignores is_published serves each workflow's latest
    # version: a draft that hides the published version behind it. Reading
    # that list would miss duplicates, so it is refused.
    page = _page([_workflow("wf-x", app="other"), _workflow("wf-a", status=status)])
    with pytest.raises(WorkflowListContractError) as exc:
        await _walk([page])
    assert "is_published" in str(exc.value)
    assert not exc.value.effective_retryable


async def test_a_match_on_a_later_node_of_the_dag_is_found():
    record = _workflow("wf-a")
    record["dag"] = {
        "first": {"app_name": "other", "inputs": {}},
        "second": record["dag"]["extract"],
    }
    assert (await _walk([_page([record])])).slugs == ("wf-a",)


async def test_a_record_with_oddly_typed_fields_is_skipped():
    odd = [
        {"slug": "a", "status": "PUBLISHED", "dag": None},
        {"slug": "b", "status": "PUBLISHED", "dag": {"x": "not-a-dict"}},
        {"slug": "c", "status": "PUBLISHED", "dag": {"x": {"app_name": APP}}},
    ]
    assert (await _walk([_page(odd + [_workflow("wf-a")])])).slugs == ("wf-a",)


# --- the answer ---------------------------------------------------------------


async def test_exclude_slug_leaves_the_caller_out_and_names_the_other():
    result = await _walk(
        [_page([_workflow("self"), _workflow("wf-a")])], exclude_slug="self"
    )
    assert result.slugs == ("wf-a",)
    assert result.has_overlap


async def test_only_the_callers_own_workflow_is_no_overlap():
    result = await _walk([_page([_workflow("self")])], exclude_slug="self")
    assert result.slugs == ()
    assert result.complete
    assert not result.has_overlap
    assert result.self_matched


async def test_the_callers_own_workflow_matched_is_seen_and_matched():
    result = await _walk([_page([_workflow("self")])], exclude_slug="self")
    assert result.self_seen
    assert result.self_matched


async def test_a_caller_with_no_published_version_is_neither_seen_nor_matched():
    # A test run of a version never published: the slug is not on the
    # published list at all, which the caller can tell from shape drift.
    result = await _walk([_page([_workflow("wf-x", app="other")])], exclude_slug="self")
    assert result.complete
    assert not result.has_overlap
    assert not result.self_seen
    assert not result.self_matched


async def test_a_record_shape_the_walk_cannot_read_is_seen_but_not_matched():
    # The engine renames app_name: the caller's own published workflow is on
    # the list but matches nothing, so "no overlap" comes with self_seen=True
    # and self_matched=False for the caller to refuse.
    drifted = _workflow("self")
    drifted["dag"]["extract"]["appName"] = drifted["dag"]["extract"].pop("app_name")
    result = await _walk([_page([drifted])], exclude_slug="self")
    assert result.complete
    assert not result.has_overlap
    assert result.self_seen
    assert not result.self_matched


async def test_the_callers_workflow_on_another_connection_is_seen_but_not_matched():
    result = await _walk(
        [_page([_workflow("self", conn=OTHER_CONN)])], exclude_slug="self"
    )
    assert result.self_seen
    assert not result.self_matched


async def test_self_seen_and_matched_are_false_without_an_exclude_slug():
    result = await _walk([_page([_workflow("wf-a")])])
    assert not result.self_seen
    assert not result.self_matched


def test_a_result_built_without_self_seen_still_constructs_and_fails_closed():
    # A result built with only the earlier fields keeps its earlier meaning:
    # an unmatched caller reads as shape drift, the reading that blocks.
    result = OtherPublishedWorkflows(
        slugs=(),
        exclude_slug="self",
        self_matched=False,
        complete=True,
        pages_read=1,
        workflows_seen=1,
        passes=2,
    )
    assert result.self_seen


async def test_a_self_match_shifted_onto_a_later_page_is_counted_once():
    pages = [
        _page(_filler(2) + [_workflow("self")], has_more=True),
        _page([_workflow("self")] + _filler(2, prefix="y")),
    ]
    result = await _walk(pages, exclude_slug="self")
    assert result.self_matched
    assert result.slugs == ()


async def test_without_exclude_one_match_is_not_an_overlap_but_two_are():
    assert not (await _walk([_page([_workflow("wf-a")])])).has_overlap
    assert (await _walk([_page([_workflow("wf-a"), _workflow("wf-b")])])).has_overlap


# --- the walk ---------------------------------------------------------------


async def test_the_walk_stops_at_the_first_other_when_excluding():
    requested = []
    pages = {
        0: _page([_workflow("self")], has_more=True),
        1: _page([_workflow("wf-a")], has_more=True),
    }
    async with _serve(pages, requested) as client:
        result = await other_published_workflows(
            CONN, APP, exclude_slug="self", client=client
        )
    assert result.slugs == ("wf-a",)
    assert not result.complete
    assert result.passes == 1
    assert result.pages_read == 2
    assert requested == [0, 1]


async def test_the_walk_stops_at_the_second_match_without_exclude():
    requested = []
    pages = {
        0: _page([_workflow("wf-a")], has_more=True),
        1: _page([_workflow("wf-b")], has_more=True),
    }
    async with _serve(pages, requested) as client:
        result = await other_published_workflows(CONN, APP, client=client)
    assert result.slugs == ("wf-a", "wf-b")
    assert not result.complete
    assert requested == [0, 1]


async def test_a_last_page_holding_the_deciding_match_is_complete():
    result = await _walk(
        [_page([_workflow("wf-a")], has_more=True), _page([_workflow("wf-b")])]
    )
    assert result.slugs == ("wf-a", "wf-b")
    assert result.complete


async def test_a_match_on_a_later_page_is_found():
    pages = [_page(_filler(1), has_more=True), _page([_workflow("wf-a")])]
    assert (await _walk(pages)).slugs == ("wf-a",)


async def test_an_empty_page_ends_the_walk():
    result = await _walk(
        [_page([_workflow("wf-a")], has_more=True), _page([], has_more=True)]
    )
    assert result.slugs == ("wf-a",)
    assert result.complete


async def test_an_empty_page_needs_no_has_more_flag():
    pages = [_page([_workflow("wf-a")], has_more=True), {"data": []}]
    assert (await _walk(pages)).complete


async def test_a_workflow_served_again_after_the_list_shifted_is_counted_once():
    # A workflow created mid-walk pushes the last record of page 0 onto page 1.
    pages = [
        _page(_filler(2) + [_workflow("wf-a")], has_more=True),
        _page([_workflow("wf-a")] + _filler(2, prefix="y")),
    ]
    result = await _walk(pages)
    assert result.slugs == ("wf-a",)
    assert result.workflows_seen == 5


# --- loops --------------------------------------------------------------------


async def test_an_engine_serving_the_same_page_forever_fails_fatally():
    page = _page(_filler(2), has_more=True)
    with pytest.raises(WorkflowListContractError) as exc:
        await _walk_handler(lambda _r: httpx.Response(200, json=page))
    assert "not paging" in str(exc.value)
    assert not exc.value.effective_retryable


async def test_an_engine_cycling_between_pages_fails_fatally():
    pages = [_page(_filler(2, "a"), True), _page(_filler(2, "b"), True)]

    def handler(request):
        return httpx.Response(200, json=pages[int(request.url.params["page"]) % 2])

    with pytest.raises(WorkflowListContractError):
        await _walk_handler(handler)


async def test_a_list_that_never_ends_hits_the_page_backstop(monkeypatch):
    monkeypatch.setattr(published_workflows, "_MAX_PAGES", 3)

    def handler(request):
        page = request.url.params["page"]
        return httpx.Response(200, json=_page(_filler(1, f"p{page}-"), True))

    with pytest.raises(WorkflowListContractError) as exc:
        await _walk_handler(handler)
    assert "within 3 pages" in str(exc.value)


# --- retries ------------------------------------------------------------------


@pytest.mark.parametrize("status", [429, 500, 503])
async def test_a_transient_status_is_retried_in_place(status):
    requested = []
    calls = {"n": 0}

    def handler(request):
        page = int(request.url.params["page"])
        requested.append(page)
        if page == 1 and calls["n"] < 2:
            calls["n"] += 1
            return httpx.Response(status)
        return httpx.Response(
            200,
            json=_page([_workflow("wf-a")], has_more=True)
            if page == 0
            else _page([_workflow("wf-b")]),
        )

    result = await _walk_handler(handler)
    assert result.slugs == ("wf-a", "wf-b")
    assert requested == [0, 1, 1, 1]


async def test_a_transport_error_is_retried():
    calls = {"n": 0}

    def handler(_request):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("refused")
        return httpx.Response(200, json=_page([_workflow("wf-a")]))

    assert (await _walk_handler(handler)).slugs == ("wf-a",)


async def test_a_page_failing_every_retry_raises_a_retryable_error():
    calls = {"n": 0}

    def handler(_request):
        calls["n"] += 1
        return httpx.Response(503)

    with pytest.raises(WorkflowListUnavailableError) as exc:
        await _walk_handler(handler)
    assert isinstance(exc.value, DependencyUnavailableError)
    assert exc.value.effective_retryable
    assert calls["n"] == 4


# --- fatal causes -------------------------------------------------------------


@pytest.mark.parametrize("status", [400, 401, 403, 404])
async def test_a_refused_request_is_fatal_and_not_retried(status):
    calls = {"n": 0}

    def handler(_request):
        calls["n"] += 1
        return httpx.Response(status)

    with pytest.raises(WorkflowListContractError) as exc:
        await _walk_handler(handler)
    assert calls["n"] == 1
    assert not exc.value.effective_retryable
    assert type(exc.value).audience is Audience.PLATFORM


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, content=b"<html>not json</html>"),
        httpx.Response(200, json=[]),
        httpx.Response(200, json={"data": {}}),
    ],
    ids=["not-json", "not-an-object", "data-not-a-list"],
)
async def test_a_malformed_body_is_fatal(response):
    with pytest.raises(WorkflowListContractError):
        await _walk({0: response})


@pytest.mark.parametrize("slug", [None, ""])
async def test_a_matching_record_without_a_slug_is_fatal(slug):
    with pytest.raises(WorkflowListContractError):
        await _walk([_page([_workflow(slug)])])


@pytest.mark.parametrize("has_more", [None, "yes"])
async def test_a_page_without_a_boolean_has_more_is_fatal(has_more):
    with pytest.raises(WorkflowListContractError):
        await _walk([_page([_workflow("wf-a")], has_more=has_more)])


# --- inputs and configuration -------------------------------------------------


@pytest.mark.parametrize(
    ("qn", "app", "exclude"),
    [("", APP, None), (CONN, "", None), (CONN, APP, "")],
    ids=["connection", "app", "exclude_slug"],
)
async def test_an_empty_argument_is_refused_before_any_request(qn, app, exclude):
    def refuse(_request):
        raise AssertionError("no request expected")

    async with httpx.AsyncClient(transport=httpx.MockTransport(refuse)) as client:
        with pytest.raises(WorkflowListInputError):
            await other_published_workflows(
                qn, app, exclude_slug=exclude, client=client
            )


async def test_the_endpoint_is_read_whole_from_configuration(monkeypatch):
    monkeypatch.setattr(constants, "AE_WORKFLOWS_ENDPOINT", "http://stub/any/route")
    urls = []

    def handler(request):
        urls.append(request.url.copy_with(query=None))
        return httpx.Response(200, json=_page([]))

    await _walk_handler(handler)
    assert set(urls) == {httpx.URL("http://stub/any/route")}


async def test_the_walk_asks_for_published_workflows_system_ones_included_100_a_page():
    params = []

    def handler(request):
        params.append(dict(request.url.params))
        return httpx.Response(200, json=_page([]))

    await _walk_handler(handler)
    assert params[0] == {
        "is_published": "true",
        "include_system": "true",
        "page_size": "100",
        "page": "0",
    }


# --- a list that changes while it is read -------------------------------------


def _live_list(workflows, *, page_size=3, on_request=None):
    """A handler paging a mutable list by offset, as the engine does.

    ``on_request(page, workflows)`` runs before each page is served, so a test
    can change the list between requests.
    """
    requests = {"n": 0}

    def handler(request):
        page = int(request.url.params["page"])
        requests["n"] += 1
        if on_request is not None:
            on_request(requests["n"], workflows)
        start = page * page_size
        records = workflows[start : start + page_size]
        return httpx.Response(
            200, json=_page(records, has_more=start + page_size < len(workflows))
        )

    return handler


async def test_a_deletion_that_hides_a_match_is_caught_by_the_second_read():
    # Page size 3: [n0 n1 n2 | wf-a n3]. n0 is deleted after page 0 is read,
    # so wf-a moves back onto page 0 and the first read never sees it.
    workflows = _filler(3, "n") + [_workflow("wf-a"), _workflow("n3", app="other")]

    def delete_after_first_page(request_number, wfs):
        if request_number == 2:
            del wfs[0]

    result = await _walk_handler(
        _live_list(workflows, on_request=delete_after_first_page),
        exclude_slug="self",
    )
    assert result.slugs == ("wf-a",)
    assert result.has_overlap
    assert result.passes == 2


async def test_no_overlap_is_reported_only_once_two_reads_agree():
    workflows = _filler(4) + [_workflow("self")]
    result = await _walk_handler(_live_list(workflows), exclude_slug="self")
    assert not result.has_overlap
    assert result.complete
    assert result.passes == 2
    assert result.pages_read == 4


async def test_a_list_changing_during_every_read_raises_a_retryable_error():
    workflows = _filler(4)

    def insert_every_request(request_number, wfs):
        wfs.insert(0, _workflow(f"new{request_number}", app="other"))

    with pytest.raises(WorkflowListUnavailableError) as exc:
        await _walk_handler(
            _live_list(workflows, on_request=insert_every_request),
            exclude_slug="self",
        )
    assert "changed during each of 3 reads" in str(exc.value)
    assert exc.value.effective_retryable


# --- secrets in the endpoint ---------------------------------------------------

_SECRET_ENDPOINT = (
    "http://user:s3cret@ae.example:8000/api/tok-abc123/v1/workflows?token=q9z#frag"
)


@pytest.mark.parametrize(
    ("status", "error", "outcome"),
    [
        (503, WorkflowListUnavailableError, "failed after retries"),
        (404, WorkflowListContractError, "was refused"),
    ],
)
async def test_a_failure_names_the_endpoint_without_its_secrets(
    monkeypatch, status, error, outcome
):
    monkeypatch.setattr(constants, "AE_WORKFLOWS_ENDPOINT", _SECRET_ENDPOINT)
    with pytest.raises(error) as exc:
        await _walk_handler(lambda _r: httpx.Response(status))
    details = exc.value.to_failure_details()
    # Everything a consumer can render: the envelope, and the exception with
    # its whole cause/context chain as a traceback shows it.
    rendered = " ".join(
        [
            str(exc.value),
            details.model_dump_json(),
            *traceback.format_exception(exc.value),
        ]
    )
    for secret in ("user", "s3cret", "tok-abc123", "q9z", "frag"):
        assert secret not in rendered
    assert details.cause_repr is None
    assert exc.value.__cause__ is None
    assert exc.value.__context__ is None
    assert details.message == (
        f"Workflow list page 0 at http://ae.example:8000 {outcome}: HTTP {status}"
    )
    if error is WorkflowListUnavailableError:
        assert details.evidence["target"] == "http://ae.example:8000"
        assert details.evidence["network_error"] == f"HTTP {status}"
