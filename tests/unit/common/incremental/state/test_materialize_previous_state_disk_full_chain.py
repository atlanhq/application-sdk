"""Disk-full nested in a wrapping exception still surfaces as disk-full."""

import errno
import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from application_sdk import constants
from application_sdk.common import atomic
from application_sdk.common.incremental.incremental_errors import StateDownloadError
from application_sdk.common.incremental.state.state_writer import (
    materialize_previous_state,
)
from application_sdk.errors import DiskFullError


def _store(exc: BaseException) -> MagicMock:
    store = MagicMock()
    store.s3_prefix = "persistent-artifacts/apps/example-app/connection/c"
    store.probe = AsyncMock(return_value=MagicMock(name="snapshot"))
    store.materialize = AsyncMock(side_effect=exc)
    return store


def _wrapped_enospc() -> RuntimeError:
    path = os.path.join(atomic.TEMPORARY_PATH, "artifacts/x/previous_state/y")
    try:
        try:
            raise OSError(errno.ENOSPC, "No space left on device", path)
        except OSError as inner:
            raise RuntimeError("chunk write failed") from inner
    except RuntimeError as outer:
        return outer


async def test_enospc_in_the_cause_chain_surfaces_as_disk_full(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(constants, "ENABLE_ATLAN_UPLOAD", False)
    with pytest.raises(DiskFullError) as raised:
        await materialize_previous_state(_store(_wrapped_enospc()), tmp_path / "p")
    assert not isinstance(raised.value, StateDownloadError)
    assert isinstance(raised.value, DiskFullError)
