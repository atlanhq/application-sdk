"""AE's workflow listing never passes a prefix off as the whole list.

The missing-trigger hint reads a slug's absence from this listing as "no such
workflow on the tenant". A listing cut off at the page budget, or one whose page
carried no ``data``, would make that claim about workflows nobody read.

``scan_workflow_slugs`` keeps what it read and marks it incomplete;
the deprecated ``list_workflow_slugs`` answers ``None`` for it.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from application_sdk.testing.harness.automation_engine import WorkflowSlugScan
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


def _pages(total: int) -> list[AEResponse]:
    return [_page(i, has_more=i < total - 1) for i in range(total)]


class TestScan:
    def test_a_listing_longer_than_the_page_budget_is_incomplete(self) -> None:
        client = _make_client()
        with patch.object(
            client._ae, "_request", side_effect=_pages(_WORKFLOW_SCAN_MAX_PAGES + 1)
        ) as mock_req:
            scan = run_sync(client._ae.scan_workflow_slugs())
        assert mock_req.call_count == _WORKFLOW_SCAN_MAX_PAGES
        assert scan.complete is False
        # What was read is kept: a near-match among it is still real.
        assert len(scan.slugs) == _WORKFLOW_SCAN_MAX_PAGES * 100

    def test_a_listing_that_ends_on_the_last_budgeted_page_is_complete(
        self,
    ) -> None:
        client = _make_client()
        with patch.object(
            client._ae, "_request", side_effect=_pages(_WORKFLOW_SCAN_MAX_PAGES)
        ):
            scan = run_sync(client._ae.scan_workflow_slugs())
        assert scan.complete is True
        assert len(scan.slugs) == _WORKFLOW_SCAN_MAX_PAGES * 100
        assert scan.slugs[-1] == f"wf-{_WORKFLOW_SCAN_MAX_PAGES - 1}-99"

    def test_a_first_page_without_data_is_incomplete(self) -> None:
        client = _make_client()
        page = AEResponse(200, {"pagination_info": {"has_more": False}})
        with patch.object(client._ae, "_request", return_value=page):
            scan = run_sync(client._ae.scan_workflow_slugs())
        assert scan == WorkflowSlugScan(slugs=(), complete=False)

    def test_a_later_page_without_data_keeps_the_pages_before(self) -> None:
        client = _make_client()
        pages = [_page(0, has_more=True), AEResponse(200, {"data": None})]
        with patch.object(client._ae, "_request", side_effect=pages):
            scan = run_sync(client._ae.scan_workflow_slugs())
        assert scan.complete is False
        assert len(scan.slugs) == 100

    def test_a_later_failed_page_keeps_the_pages_before(self) -> None:
        client = _make_client()
        pages = [_page(0, has_more=True), AEResponse(503, {})]
        with patch.object(client._ae, "_request", side_effect=pages):
            scan = run_sync(client._ae.scan_workflow_slugs())
        assert scan.complete is False
        assert len(scan.slugs) == 100

    @pytest.mark.parametrize(
        "pagination",
        [None, {}, {"has_more": None}, {"has_more": 0}, {"has_more": "false"}],
        ids=["no-pagination", "no-flag", "null", "int", "string"],
    )
    def test_a_non_empty_page_without_a_boolean_has_more_is_incomplete(
        self, pagination: dict[str, object] | None
    ) -> None:
        # Nothing says the listing ended, so a slug on an unread page would
        # otherwise read as absent.
        body: dict[str, object] = {"data": [{"slug": "wf-a"}]}
        if pagination is not None:
            body["pagination_info"] = pagination
        client = _make_client()
        with patch.object(client._ae, "_request", return_value=AEResponse(200, body)):
            scan = run_sync(client._ae.scan_workflow_slugs())
        assert scan == WorkflowSlugScan(slugs=("wf-a",), complete=False)

    def test_an_empty_page_ends_the_listing_without_a_flag(self) -> None:
        client = _make_client()
        pages = [_page(0, has_more=True), AEResponse(200, {"data": []})]
        with patch.object(client._ae, "_request", side_effect=pages):
            scan = run_sync(client._ae.scan_workflow_slugs())
        assert scan.complete is True
        assert len(scan.slugs) == 100

    def test_an_empty_data_list_is_a_complete_answer(self) -> None:
        client = _make_client()
        page = AEResponse(200, {"data": [], "pagination_info": {"has_more": False}})
        with patch.object(client._ae, "_request", return_value=page):
            scan = run_sync(client._ae.scan_workflow_slugs())
        assert scan == WorkflowSlugScan(slugs=(), complete=True)


class TestDeprecatedList:
    def _list(self, pages: list[AEResponse]) -> list[str] | None:
        client = _make_client()
        with (
            patch.object(client._ae, "_request", side_effect=pages),
            pytest.warns(DeprecationWarning, match="scan_workflow_slugs"),
        ):
            return run_sync(client._ae.list_workflow_slugs())

    def test_it_warns_and_answers_a_complete_listing(self) -> None:
        assert self._list(_pages(2)) == [
            *(f"wf-0-{n}" for n in range(100)),
            *(f"wf-1-{n}" for n in range(100)),
        ]

    def test_a_listing_longer_than_the_page_budget_answers_none(self) -> None:
        assert self._list(_pages(_WORKFLOW_SCAN_MAX_PAGES + 1)) is None

    def test_a_first_page_without_data_answers_none(self) -> None:
        assert self._list([AEResponse(200, {"pagination_info": {}})]) is None
