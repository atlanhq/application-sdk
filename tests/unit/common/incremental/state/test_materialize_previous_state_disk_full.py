"""A full local volume while materializing the previous state (a production RCA).

The previous state is downloaded from the object store onto the worker's local
temporary path. When that local volume is full, the failure is the worker's
disk, not the object store, and must surface as the typed disk-full error
(with its "free or expand the volume" remediation) rather than as a
state-download (dependency unavailable) failure.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from application_sdk.common import atomic
from application_sdk.common.incremental.state.state_writer import (
    materialize_previous_state,
)
from application_sdk.errors import DiskFullError


def _store_whose_materialize_raises(exc: BaseException) -> MagicMock:
    store = MagicMock()
    store.s3_prefix = (
        "persistent-artifacts/apps/example-app/connection/customer_123/current-state"
    )
    store.probe = AsyncMock(return_value=MagicMock())
    store.materialize = AsyncMock(side_effect=exc)
    return store


async def _raised_by(coro) -> BaseException:
    try:
        await coro
    except BaseException as exc:  # noqa: BLE001 - the test inspects whatever escapes
        return exc
    pytest.fail("materialize_previous_state returned instead of raising")


def _enospc_under_temporary_path() -> OSError:
    path = os.path.join(
        atomic.TEMPORARY_PATH,
        "artifacts/apps/example-app/workflows/example-run-extract",
    )
    return OSError(errno.ENOSPC, "No space left on device", path)


async def test_enospc_from_materialize_surfaces_as_disk_full(tmp_path: Path) -> None:
    store = _store_whose_materialize_raises(_enospc_under_temporary_path())

    raised = await _raised_by(materialize_previous_state(store, tmp_path / "previous"))

    assert isinstance(raised, DiskFullError), (
        f"local ENOSPC reported as {type(raised).__name__}, not DiskFullError"
    )
    assert raised.code == "RESOURCE_EXHAUSTED_DISK_FULL"


async def test_enospc_with_explicit_snapshot_surfaces_as_disk_full(
    tmp_path: Path,
) -> None:
    store = _store_whose_materialize_raises(_enospc_under_temporary_path())

    raised = await _raised_by(
        materialize_previous_state(store, tmp_path / "previous", snapshot=MagicMock())
    )

    assert isinstance(raised, DiskFullError), (
        f"local ENOSPC reported as {type(raised).__name__}, not DiskFullError"
    )


async def test_typed_disk_full_from_materialize_is_not_rewrapped(
    tmp_path: Path,
) -> None:
    disk_full = DiskFullError(
        message="local write failed: no space left on device",
        path=os.path.join(atomic.TEMPORARY_PATH, "x"),
        operation="local write",
    )
    store = _store_whose_materialize_raises(disk_full)

    raised = await _raised_by(materialize_previous_state(store, tmp_path / "previous"))

    assert isinstance(raised, DiskFullError), (
        f"DiskFullError re-raised as {type(raised).__name__}"
    )
