"""A full local volume reached through a wrapped error while materializing state.

A download client can wrap the ``OSError`` it hit while writing the previous
state onto the worker's local volume. The disk-full error must still surface
as the typed disk-full error, not as a state-download failure, and on a
Self-Deployed Runtime agent as the agent-owned variant (a production RCA).
"""

from __future__ import annotations

import errno
import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from application_sdk.common import atomic
from application_sdk.common.incremental.incremental_errors import StateDownloadError
from application_sdk.common.incremental.state.state_writer import (
    materialize_previous_state,
)
from application_sdk.common.incremental.state.store import CurrentStateStore
from application_sdk.errors import DiskFullError, SdrDiskFullError


class _DownloadClientError(Exception):
    """Stands in for a storage client's own error type."""


def _enospc() -> OSError:
    path = os.path.join(
        atomic.TEMPORARY_PATH,
        "artifacts/apps/example-app/workflows/example-run-extract",
    )
    return OSError(errno.ENOSPC, "No space left on device", path)


def _wrapped(inner: BaseException) -> _DownloadClientError:
    try:
        try:
            raise inner
        except BaseException as exc:
            raise _DownloadClientError("download failed") from exc
    except _DownloadClientError as wrapper:
        return wrapper


def _store_raising(exc: BaseException) -> MagicMock:
    store = MagicMock()
    store.s3_prefix = "persistent-artifacts/apps/example-app/current-state"
    store.probe = AsyncMock(return_value=MagicMock())
    store.materialize = AsyncMock(side_effect=exc)
    return store


async def _raised_by(coro) -> BaseException:
    try:
        await coro
    except BaseException as exc:  # noqa: BLE001 - the test inspects whatever escapes
        return exc
    pytest.fail("materialize_previous_state returned instead of raising")


async def test_wrapped_enospc_surfaces_as_disk_full(tmp_path: Path) -> None:
    store = _store_raising(_wrapped(_enospc()))

    raised = await _raised_by(materialize_previous_state(store, tmp_path / "prev"))

    assert isinstance(raised, DiskFullError), type(raised).__name__
    assert raised.code == "RESOURCE_EXHAUSTED_DISK_FULL"


async def test_wrapped_typed_disk_full_is_surfaced_unchanged(tmp_path: Path) -> None:
    disk_full = DiskFullError(
        message="local write failed: no space left on device",
        path=os.path.join(atomic.TEMPORARY_PATH, "x"),
        operation="local write",
    )
    store = _store_raising(_wrapped(disk_full))

    raised = await _raised_by(materialize_previous_state(store, tmp_path / "prev"))

    assert raised is disk_full


async def test_enospc_in_exception_group_surfaces_as_disk_full(tmp_path: Path) -> None:
    """The download fan-out raises a group when a leaf is not a StorageError."""
    group = ExceptionGroup("downloads", [RuntimeError("sibling"), _enospc()])

    raised = await _raised_by(
        materialize_previous_state(_store_raising(group), tmp_path / "prev")
    )

    assert isinstance(raised, DiskFullError), type(raised).__name__


async def test_other_failures_stay_state_download_errors(tmp_path: Path) -> None:
    raised = await _raised_by(
        materialize_previous_state(
            _store_raising(RuntimeError("boom")), tmp_path / "prev"
        )
    )

    assert isinstance(raised, StateDownloadError), type(raised).__name__


async def test_store_types_a_full_volume_at_its_first_write(tmp_path: Path) -> None:
    """``materialize`` itself names the step and the free space, not just the path."""
    dest = tmp_path / "prev"
    snapshot = MagicMock(_objects=(), keys=())

    with patch.object(Path, "mkdir", side_effect=_enospc()):
        raised = await _raised_by(
            CurrentStateStore("persistent-artifacts/current-state").materialize(
                snapshot, dest
            )
        )

    assert isinstance(raised, DiskFullError), type(raised).__name__
    assert raised.operation == "previous state download"
    assert raised.path == str(dest)
    assert raised.free_bytes is not None


async def test_enospc_on_sdr_agent_surfaces_as_sdr_disk_full(tmp_path: Path) -> None:
    store = _store_raising(_enospc())

    with patch.object(atomic, "is_sdr_worker", return_value=True):
        raised = await _raised_by(materialize_previous_state(store, tmp_path / "prev"))

    assert isinstance(raised, SdrDiskFullError), type(raised).__name__
