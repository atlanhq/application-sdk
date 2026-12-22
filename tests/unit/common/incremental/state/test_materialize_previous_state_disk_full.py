"""Disk-full while materializing the previous state is a local-volume failure.

Regression for a production RCA: a Self-Deployed Runtime agent whose local
temporary volume was full failed ``read_current_state`` with ENOSPC while
writing the previous snapshot to disk. The failure reached the customer as a
state-download (object-store dependency) outage instead of the disk-full
class that tells the volume's owner to free or grow it.
"""

import errno
import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from application_sdk import constants
from application_sdk.common import atomic
from application_sdk.common.atomic import ensure_free_space
from application_sdk.common.incremental.incremental_errors import StateDownloadError
from application_sdk.common.incremental.state.state_writer import (
    materialize_previous_state,
)
from application_sdk.errors import DiskFullError, SdrDiskFullError


def _store_whose_materialize_raises(exc: BaseException) -> MagicMock:
    store = MagicMock()
    store.s3_prefix = "persistent-artifacts/apps/example-app/connection/customer_123"
    store.probe = AsyncMock(return_value=MagicMock(name="snapshot"))
    store.materialize = AsyncMock(side_effect=exc)
    return store


async def _raised_by_materialize(store: MagicMock, dest: Path) -> BaseException:
    try:
        await materialize_previous_state(store, dest)
    except Exception as exc:  # noqa: BLE001 - the test inspects the raised class
        return exc
    pytest.fail("materialize_previous_state did not raise")


def _enospc_under_temporary_path() -> OSError:
    path = os.path.join(
        atomic.TEMPORARY_PATH,
        "artifacts/apps/example-app/workflows/example-run-extract/previous_state/x",
    )
    return OSError(errno.ENOSPC, "No space left on device", path)


async def test_enospc_on_an_sdr_agent_surfaces_as_sdr_disk_full(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(constants, "ENABLE_ATLAN_UPLOAD", True)
    store = _store_whose_materialize_raises(_enospc_under_temporary_path())

    raised = await _raised_by_materialize(store, tmp_path / "previous")

    assert not isinstance(raised, StateDownloadError)
    assert isinstance(raised, SdrDiskFullError)


async def test_enospc_on_a_hosted_worker_surfaces_as_disk_full(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(constants, "ENABLE_ATLAN_UPLOAD", False)
    store = _store_whose_materialize_raises(_enospc_under_temporary_path())

    raised = await _raised_by_materialize(store, tmp_path / "previous")

    assert not isinstance(raised, StateDownloadError)
    assert isinstance(raised, DiskFullError)


async def test_an_already_typed_disk_full_error_is_not_rewrapped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(constants, "ENABLE_ATLAN_UPLOAD", True)
    monkeypatch.setattr(atomic, "_free_bytes", lambda _path: 616 * 1024)
    with pytest.raises(DiskFullError) as guarded:
        ensure_free_space(tmp_path / "chunk", 860 * 1024, operation="state write")
    store = _store_whose_materialize_raises(guarded.value)

    raised = await _raised_by_materialize(store, tmp_path / "previous")

    assert not isinstance(raised, StateDownloadError)
    assert raised is guarded.value
