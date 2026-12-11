"""A run listing the harness cannot parse is not AE saying "no such run".

``find_run_created_since`` decides whether an ambiguous submit landed, and
``snapshot_runs`` records the runs to exclude before an action. Both read
``GET /automation/api/v1/runs``, whose envelope is ``{"data": [...]}``. A 2xx in
any other shape — a renamed or nested envelope, a bare object, text — was not
read, so it must leave the lookup inconclusive and the snapshot ``None``.
Reading it as an empty listing would report a change of response shape as
proof of absence: event triage would be pointed at the trigger, and a
non-idempotent submit could be re-POSTed.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from unittest.mock import patch

import pytest

from application_sdk.testing.harness._poll import fake_clock
from application_sdk.testing.harness.automation_engine._response import AEResponse
from application_sdk.testing.harness.automation_engine.client import AEClient
from application_sdk.testing.harness.automation_engine.retry import (
    RunLookup,
    newest_run_since,
    run_listing_rows,
)

_NOW = datetime.now(UTC)
_RUN = {"guid": "run-1", "created_at": _NOW.isoformat()}

# Bodies that are 2xx but carry no ``data`` list. Each holds a run created now,
# so a reader that fell back to some other key would find it.
_UNREADABLE_BODIES: list[Any] = [
    pytest.param({"records": [_RUN]}, id="renamed-envelope"),
    pytest.param({"data": {"records": [_RUN]}}, id="nested-envelope"),
    pytest.param({"data": None}, id="data-null"),
    pytest.param({}, id="empty-object"),
    pytest.param("<html>gateway</html>", id="text-body"),
]


def _client() -> AEClient:
    return AEClient("https://tenant.example.com", "tok")


class TestRunListingRows:
    def test_the_data_list_is_the_listing(self) -> None:
        assert run_listing_rows({"data": [_RUN]}) == [_RUN]

    def test_an_empty_data_list_is_a_read_listing(self) -> None:
        assert run_listing_rows({"data": []}) == []

    @pytest.mark.parametrize("body", _UNREADABLE_BODIES)
    def test_any_other_body_is_unreadable(self, body: Any) -> None:
        assert run_listing_rows(body) is None

    def test_newest_run_since_still_reads_the_data_list(self) -> None:
        assert newest_run_since({"data": [_RUN]}, _NOW) == "run-1"
        assert newest_run_since({"records": [_RUN]}, _NOW) is None


class TestFindRunCreatedSince:
    async def _lookup(self, body: Any, status: int = 200) -> RunLookup:
        client = _client()
        with (
            fake_clock(),
            patch.object(client, "_request", return_value=AEResponse(status, body)),
        ):
            return await client.find_run_created_since(
                "slug", _NOW, timeout_seconds=1, interval_seconds=1
            )

    @pytest.mark.parametrize("body", _UNREADABLE_BODIES)
    async def test_a_2xx_without_a_data_list_is_inconclusive(self, body: Any) -> None:
        lookup = await self._lookup(body)
        assert lookup.run_id is None
        assert lookup.conclusive is False

    async def test_an_empty_data_list_is_proof_of_absence(self) -> None:
        lookup = await self._lookup({"data": []})
        assert lookup == RunLookup(run_id=None, conclusive=True)

    async def test_a_listed_run_is_found(self) -> None:
        lookup = await self._lookup({"data": [_RUN]})
        assert lookup == RunLookup(run_id="run-1", conclusive=True)


class TestSnapshotRuns:
    @pytest.mark.parametrize("body", _UNREADABLE_BODIES)
    async def test_a_2xx_without_a_data_list_is_no_snapshot(self, body: Any) -> None:
        client = _client()
        with patch.object(client, "_request", return_value=AEResponse(200, body)):
            assert await client.snapshot_runs("slug") is None

    async def test_an_empty_data_list_is_an_empty_snapshot(self) -> None:
        client = _client()
        with patch.object(
            client, "_request", return_value=AEResponse(200, {"data": []})
        ):
            snapshot = await client.snapshot_runs("slug")
        assert snapshot is not None
        assert snapshot.run_ids == frozenset()

    async def test_listed_runs_are_snapshotted(self) -> None:
        client = _client()
        with patch.object(
            client, "_request", return_value=AEResponse(200, {"data": [_RUN]})
        ):
            snapshot = await client.snapshot_runs("slug")
        assert snapshot is not None
        assert snapshot.run_ids == frozenset({"run-1"})
