"""Find the other published workflows of an app on one connection.

Two published workflows of the same app on one connection share that
connection's saved state and corrupt it when they save at the same time. The
tenant's automation engine (AE) is the only place that knows which workflows
exist, so an app that needs a single workflow per connection asks it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

import httpx

from application_sdk import constants
from application_sdk.common.backoff import Backoff, retry_async
from application_sdk.errors.categories import Audience
from application_sdk.errors.leaves import (
    DependencyUnavailableError,
    InternalError,
    InvalidInputError,
)
from application_sdk.observability.logger_adaptor import get_logger

__all__ = [
    "OtherPublishedWorkflows",
    "WorkflowListContractError",
    "WorkflowListInputError",
    "WorkflowListUnavailableError",
    "other_published_workflows",
]

logger = get_logger(__name__)

#: Bound on one page request.
_PAGE_TIMEOUT_SECONDS = 30.0
#: Retries of one page on a transport failure, a 5xx or a 429. A failed page is
#: retried in place, so one blip late in a long walk does not restart it.
_PAGE_BACKOFF = Backoff(base=1.0, factor=2.0, cap=8.0, max_attempts=4)
#: Records a page, the route's maximum. The default (20) makes a 2,000-workflow
#: tenant 100 requests a read instead of 20.
_PAGE_SIZE = 100
#: What the walk asks the engine for. ``is_published`` is applied before the
#: engine collapses each workflow to its latest version, so a published
#: workflow with a newer draft comes back as its latest published version:
#: without it, the draft hides the workflow. ``include_system`` keeps
#: SYSTEM-owned workflows, which the route hides by default; one on the
#: connection is still a duplicate.
_QUERY = {
    "is_published": "true",
    "include_system": "true",
    "page_size": str(_PAGE_SIZE),
}
#: Backstop on the walk. Every page must add a workflow the walk has not seen,
#: so only an engine minting new records without end could reach it: 100
#: records a page makes this 100,000 workflows, about 7 times the largest
#: tenant measured (14,140 published workflows).
_MAX_PAGES = 1_000
#: Reads of the list before a walk that keeps seeing it change gives up. An
#: answer short of an overlap needs two reads that agree.
_MAX_PASSES = 3


@dataclass(kw_only=True)
class WorkflowListInputError(InvalidInputError):
    """The caller passed an empty connection, app name or slug to exclude.

    The walk refuses rather than answering: what a missing connection means is
    the caller's decision, and an empty value would match nothing and read as
    "no other workflows".
    """

    code: ClassVar[str] = "INVALID_INPUT_AE_WORKFLOW_LIST"
    audience: ClassVar[Audience] = Audience.APP_OWNER
    message: str = "Invalid argument to other_published_workflows"


@dataclass(kw_only=True)
class WorkflowListUnavailableError(DependencyUnavailableError):
    """The automation engine did not serve a page, after retries."""

    code: ClassVar[str] = "DEPENDENCY_UNAVAILABLE_AE_WORKFLOW_LIST"
    message: str = "Could not read the tenant's workflow list"
    service: str | None = "automation-engine"


@dataclass(kw_only=True)
class WorkflowListContractError(InternalError):
    """The automation engine answered, but not in a form the walk can trust.

    A 4xx other than 429, a body that is not the expected shape, a record that
    is not ``PUBLISHED`` (the engine ignored ``is_published``), a matching
    workflow with no slug, or a list that stops paging. Retrying gets the same
    answer, so this is not retryable. The engine is the platform's, so the
    platform owns it.
    """

    code: ClassVar[str] = "INTERNAL_AE_WORKFLOW_LIST_CONTRACT"
    audience: ClassVar[Audience] = Audience.PLATFORM
    message: str = "The tenant's workflow list broke its contract"
    component: str | None = "automation-engine"


@dataclass(frozen=True, slots=True)
class OtherPublishedWorkflows:
    """What the walk of the workflow list found.

    Attributes:
        slugs: Slugs of the matching published workflows, in list order, with
            ``exclude_slug`` left out.
        exclude_slug: The slug the caller excluded, or ``None``.
        self_seen: ``True`` when the ``exclude_slug`` workflow is on the list,
            which holds published workflows only: the caller's workflow has a
            published version. ``False`` on a complete answer means it has
            none, such as a test run of a version never published. Defaults
            to ``True`` when not given, which fails closed: an unmatched
            caller then reads as shape drift.
        self_matched: ``True`` when the walk matched the ``exclude_slug``
            workflow itself: published, this app, this connection. When
            ``self_seen`` is ``True`` and the answer is complete, ``False``
            means the walk cannot recognise this app's workflows (the engine's
            record shape changed, or ``ae_app_name`` or the connection is
            wrong), so its "no overlap" cannot be trusted. The walk reports
            both and acts on neither.
        complete: ``True`` when the walk read the whole list, so ``slugs`` is
            every match. ``False`` when it stopped as soon as it had found
            enough to decide, so ``slugs`` names the first matches only.
        pages_read: Pages read, over every pass.
        workflows_seen: Distinct workflows on the last pass's pages.
        passes: Reads of the list. An overlap is decided by one; no overlap
            needs two reads that served the same pages.
    """

    slugs: tuple[str, ...]
    exclude_slug: str | None
    self_matched: bool
    complete: bool
    pages_read: int
    workflows_seen: int
    passes: int
    # Last, with a default, so a result built with the earlier fields still
    # constructs. True keeps that result's meaning: "not self_matched" stays
    # shape drift, the reading that blocks. The walk always sets it.
    self_seen: bool = True

    @property
    def has_overlap(self) -> bool:
        """``True`` when another published workflow shares the connection.

        With ``exclude_slug``, one match is another workflow. Without it, the
        caller's own workflow may be one of the matches, so it takes two.
        """
        return len(self.slugs) >= _enough(self.exclude_slug)


def _enough(exclude_slug: str | None) -> int:
    """Matches that decide the answer: see ``has_overlap``."""
    return 1 if exclude_slug is not None else 2


def _get(obj: object, key: str) -> object:
    return obj.get(key) if isinstance(obj, dict) else None


def _slug(record: object) -> str | None:
    slug = _get(record, "slug")
    return slug if isinstance(slug, str) and slug else None


def _matches(record: object, qn: str, ae_app_name: str) -> bool:
    dag = _get(record, "dag")
    if not isinstance(dag, dict):
        return False
    for node in dag.values():
        if _get(node, "app_name") != ae_app_name:
            continue
        connection = _get(_get(_get(node, "inputs"), "args"), "connection")
        if _get(_get(connection, "attributes"), "qualifiedName") == qn:
            return True
    return False


def _is_transient(exc: Exception) -> bool:
    """A failure a retry of the same request can fix."""
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        return status == 429 or status >= 500
    # A URL with an unsupported scheme is a misconfigured endpoint, not a blip.
    return isinstance(exc, httpx.TransportError) and not isinstance(
        exc, httpx.UnsupportedProtocol
    )


async def _get_page(http: httpx.AsyncClient, url: str, page: int) -> httpx.Response:
    async def call() -> httpx.Response:
        resp = await http.get(url, params={**_QUERY, "page": str(page)})
        resp.raise_for_status()
        return resp

    def log_retry(attempt: int, exc: Exception, delay: float) -> None:
        logger.warning(
            "Workflow list page %d failed (%s, attempt %d); retrying in %.1fs",
            page,
            type(exc).__name__,
            attempt,
            delay,
        )

    try:
        return await retry_async(
            call, backoff=_PAGE_BACKOFF, retry_if=_is_transient, on_retry=log_retry
        )
    except httpx.HTTPError as exc:
        failure = _failure(exc)
        transient = _is_transient(exc)
    # Raised outside the ``except``, with no ``cause``: the httpx error's text
    # holds the full request URL, which may carry a credential in a path
    # segment that no redaction recognises. As ``cause`` it would reach the
    # envelope's ``cause_repr``; raised inside the block it would still ride
    # along as ``__context__``, which the worker's failure renderer walks.
    endpoint = _endpoint(url)
    if transient:
        raise WorkflowListUnavailableError(
            message=f"Workflow list page {page} at {endpoint} failed after retries: {failure}",
            target=endpoint,
            network_error=failure,
        )
    raise WorkflowListContractError(
        message=f"Workflow list page {page} at {endpoint} was refused: {failure}",
        invariant="the workflow list answers 200, 429 or 5xx",
    )


def _endpoint(url: str) -> str:
    """The URL's scheme, host and port only, safe to put in an error.

    The endpoint is configurable, so userinfo, query, fragment or a path
    segment may carry a credential, and an error's evidence is not redacted.
    Same rule as ``clients/base.py``'s ``_endpoint``.
    """
    try:
        parsed = httpx.URL(url)
    except httpx.InvalidURL:
        return "<invalid url>"
    if not parsed.host:
        return "<invalid url>"
    return str(httpx.URL(scheme=parsed.scheme, host=parsed.host, port=parsed.port))


def _failure(exc: httpx.HTTPError) -> str:
    """The failure's kind and status, without the URL httpx embeds in it."""
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    return type(exc).__name__


def _parse_page(resp: httpx.Response, page: int) -> tuple[list[object], bool]:
    """Return the page's records and its ``has_more`` flag."""
    try:
        body: object = resp.json()
    except ValueError as exc:
        raise WorkflowListContractError(
            message=f"Workflow list page {page} is not JSON",
            invariant="the workflow list is JSON",
            cause=exc,
        ) from exc
    records = _get(body, "data")
    if not isinstance(records, list):
        raise WorkflowListContractError(
            message=f"Workflow list page {page} has no data list",
            invariant="the workflow list body has a data list",
        )
    if not records:
        return [], False
    has_more = _get(_get(body, "pagination_info"), "has_more")
    # A missing or null flag is not "no more pages": stopping on it would
    # report a partial list as complete.
    if not isinstance(has_more, bool):
        raise WorkflowListContractError(
            message=f"Workflow list page {page} has no boolean has_more flag",
            invariant="every non-empty page has a boolean pagination_info.has_more",
        )
    return list(records), has_more


def _check_inputs(
    connection_qualified_name: str, ae_app_name: str, exclude_slug: str | None
) -> None:
    for field, empty in (
        ("connection_qualified_name", not connection_qualified_name),
        ("ae_app_name", not ae_app_name),
        ("exclude_slug", exclude_slug == ""),
    ):
        if empty:
            raise WorkflowListInputError(
                message=f"other_published_workflows needs a non-empty {field}",
                field=field,
                constraint="non-empty",
            )


def _require_published(record: object, page: int) -> None:
    """Fail on a record the ``is_published`` filter should have kept out.

    An engine that ignores the filter serves each workflow's latest version, a
    draft included, and a draft hides the published version behind it. Reading
    that list would miss duplicates, so it is refused rather than read.
    """
    status = _get(record, "status")
    if status != "PUBLISHED":
        raise WorkflowListContractError(
            message=(
                f"Workflow list page {page} served a workflow with status "
                f"{status!r} despite is_published=true"
            ),
            invariant="the workflow list honours is_published=true",
        )


def _scan_page(
    records: list[object],
    page: int,
    seen: set[str],
    qn: str,
    ae_app_name: str,
) -> list[str]:
    """Return the page's new matches, the caller's own included.

    Adds the page's workflows to ``seen``.
    """
    found: list[str] = []
    progressed = False
    for record in records:
        _require_published(record, page)
        slug = _slug(record)
        if slug is not None:
            # Served again because the list shifted while it was read.
            if slug in seen:
                continue
            seen.add(slug)
            progressed = True
        if not _matches(record, qn, ae_app_name):
            continue
        # A match that cannot be named is still a workflow on the connection:
        # it must not be skipped.
        if slug is None:
            raise WorkflowListContractError(
                message=f"Workflow list page {page} has a matching workflow with no slug",
                invariant="every workflow has a slug",
            )
        found.append(slug)
    # Without this, an engine that ignores `page`, or cycles between pages, is
    # walked without end.
    if not progressed:
        raise WorkflowListContractError(
            message=(
                f"Workflow list page {page} served no workflow not already "
                "seen: the engine is not paging"
            ),
            invariant="each page of the workflow list adds new workflows",
        )
    return found


@dataclass(frozen=True, slots=True)
class _Pass:
    """One read of the list, from page 0 to its end or to an overlap."""

    found: tuple[str, ...]
    self_seen: bool
    self_matched: bool
    complete: bool
    #: Every page's slugs as served, in order: two reads of an unchanged list
    #: serve the same sequence.
    pages: tuple[tuple[str | None, ...], ...]
    workflows_seen: int


async def _read_list(
    http: httpx.AsyncClient, qn: str, ae_app_name: str, exclude_slug: str | None
) -> _Pass:
    url = constants.AE_WORKFLOWS_ENDPOINT
    seen: set[str] = set()
    found: list[str] = []
    self_matched = False
    pages: list[tuple[str | None, ...]] = []
    for page in range(_MAX_PAGES):
        records, has_more = _parse_page(await _get_page(http, url, page), page)
        pages.append(tuple(_slug(record) for record in records))
        if records:
            for slug in _scan_page(records, page, seen, qn, ae_app_name):
                if slug == exclude_slug:
                    self_matched = True
                else:
                    found.append(slug)
        complete = not records or not has_more
        if complete or len(found) >= _enough(exclude_slug):
            return _Pass(
                found=tuple(found),
                self_seen=exclude_slug in seen,
                self_matched=self_matched,
                complete=complete,
                pages=tuple(pages),
                workflows_seen=len(seen),
            )
    raise WorkflowListContractError(
        message=f"Workflow list did not end within {_MAX_PAGES} pages",
        invariant=f"the workflow list ends within {_MAX_PAGES} pages",
    )


async def _walk(
    http: httpx.AsyncClient, qn: str, ae_app_name: str, exclude_slug: str | None
) -> OtherPublishedWorkflows:
    """Read the list until an overlap is found or two reads agree.

    A match the walk found is a workflow that existed when its page was read,
    so an overlap needs no second read. An answer short of one does: pages are
    numbered offsets, so a workflow deleted from an earlier page while the list
    is read moves the next record back onto a page already read, and the walk
    never sees it. Any such change between two reads makes them serve
    different pages, so two reads that serve the same pages saw an unchanged
    list, and their answer is complete.
    """
    previous: _Pass | None = None
    pages_read = 0
    for passes in range(1, _MAX_PASSES + 1):
        read = await _read_list(http, qn, ae_app_name, exclude_slug)
        pages_read += len(read.pages)
        overlap = len(read.found) >= _enough(exclude_slug)
        if overlap or (previous is not None and read.pages == previous.pages):
            return OtherPublishedWorkflows(
                slugs=read.found,
                exclude_slug=exclude_slug,
                self_seen=read.self_seen,
                self_matched=read.self_matched,
                complete=read.complete,
                pages_read=pages_read,
                workflows_seen=read.workflows_seen,
                passes=passes,
            )
        previous = read
    raise WorkflowListUnavailableError(
        message=(
            f"The tenant's workflow list changed during each of {_MAX_PASSES} "
            "reads, so no read can be trusted to have seen every workflow"
        ),
        target=_endpoint(constants.AE_WORKFLOWS_ENDPOINT),
    )


async def other_published_workflows(
    connection_qualified_name: str,
    ae_app_name: str,
    *,
    exclude_slug: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> OtherPublishedWorkflows:
    """Find published workflows of ``ae_app_name`` on the connection.

    ``ae_app_name`` is the automation engine's name for the app, which can
    differ from the SDK app name. ``exclude_slug`` leaves the caller's own
    workflow out. The walk stops as soon as it has found enough to decide (see
    :attr:`OtherPublishedWorkflows.has_overlap`), and the result names the
    matches it found and says whether it read the whole list.

    The walk asks the automation engine for published workflows only
    (``is_published=true``), SYSTEM-owned ones included, 100 a page. The engine
    collapses each workflow to its latest version, and editing a published
    workflow makes a newer draft, so without the filter that draft would hide
    the published version. A record that is not ``PUBLISHED`` means the engine
    ignored the filter, and fails the walk rather than being misread. The
    engine filters on nothing the walk matches on (app and connection live in
    the DAG), so the walk reads the list from page 0 and matches each record
    itself. A failed page is retried in place.
    A workflow served again on a later page, because the list shifted while
    it was read, is counted once. A page with no workflow the walk has not
    already seen means the engine is not paging, and fails the walk.

    Pages are numbered offsets, so a workflow deleted mid-read can hide
    another. An overlap is reported from the read that found it; any other
    answer is reported only once two reads in a row served the same pages, so
    a "no overlap" answer costs two reads of the list.

    The walk has no overall deadline: each page has its own timeout and
    retries, but the number of pages is the tenant's. Bound the call yourself
    (``asyncio.wait_for``) when it runs inside a time budget.

    Raises:
        WorkflowListInputError: an argument is empty. No request is made.
        WorkflowListUnavailableError: a page could not be read after retries,
            or the list changed during every read. Retryable.
        WorkflowListContractError: the engine refused the request or served a
            list the walk cannot trust. Not retryable.
    """
    _check_inputs(connection_qualified_name, ae_app_name, exclude_slug)
    http = client or httpx.AsyncClient(timeout=_PAGE_TIMEOUT_SECONDS)
    try:
        return await _walk(http, connection_qualified_name, ae_app_name, exclude_slug)
    finally:
        if client is None:
            await http.aclose()
