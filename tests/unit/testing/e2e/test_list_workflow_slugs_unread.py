"""``list_workflow_slugs`` answers unknown, not a prefix, for a listing it did not finish.

The missing-trigger hint reads a slug's absence from this list as "no such
workflow on the tenant". A list cut off at the page budget, or one whose page
carried no ``data``, would make that claim about workflows nobody read.
"""

from __future__ import annotations

from unittest.mock import patch

from application_sdk.testing.harness.automation_engine._response import AEResponse
from application_sdk.testing.harness.automation_engine.client import (
    _WORKFLOW_SCAN_MAX_PAGES,
)
from application_sdk.testing.harness.bridge import run_sync
from tests.unit.testing.e2e._client_support import _make_client


def _page(index: int, *, has_more: bool) -> AEResponse:
    return AEResponse(
        200,
        {
            "data": [{"slug": f"wf-{index}-{n}"} for n in range(100)],
            "pagination_info": {"has_more": has_more},
        },
    )


def test_a_listing_longer_than_the_page_budget_answers_none() -> None:
    client = _make_client()
    total = _WORKFLOW_SCAN_MAX_PAGES + 1
    pages = [_page(i, has_more=i < total - 1) for i in range(total)]
    with patch.object(client._ae, "_request", side_effect=pages) as mock_req:
        assert run_sync(client._ae.list_workflow_slugs()) is None
    assert mock_req.call_count == _WORKFLOW_SCAN_MAX_PAGES


def test_a_listing_that_ends_on_the_last_budgeted_page_is_complete() -> None:
    client = _make_client()
    total = _WORKFLOW_SCAN_MAX_PAGES
    pages = [_page(i, has_more=i < total - 1) for i in range(total)]
    with patch.object(client._ae, "_request", side_effect=pages):
        slugs = run_sync(client._ae.list_workflow_slugs())
    assert slugs is not None
    assert len(slugs) == total * 100
    assert slugs[-1] == f"wf-{total - 1}-99"


def test_a_first_page_without_data_answers_none() -> None:
    client = _make_client()
    page = AEResponse(200, {"pagination_info": {"has_more": False}})
    with patch.object(client._ae, "_request", return_value=page):
        assert run_sync(client._ae.list_workflow_slugs()) is None


def test_a_later_page_without_data_answers_none_not_the_pages_before() -> None:
    client = _make_client()
    pages = [_page(0, has_more=True), AEResponse(200, {"data": None})]
    with patch.object(client._ae, "_request", side_effect=pages):
        assert run_sync(client._ae.list_workflow_slugs(description=None)) is None


def test_an_empty_data_list_is_an_answer() -> None:
    client = _make_client()
    page = AEResponse(200, {"data": [], "pagination_info": {"has_more": False}})
    with patch.object(client._ae, "_request", return_value=page):
        assert run_sync(client._ae.list_workflow_slugs()) == []
