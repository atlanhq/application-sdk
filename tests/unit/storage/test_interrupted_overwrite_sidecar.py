"""Regression: an overwrite interrupted after the object PUT but before its
digest sidecar is recorded must not leave the previous digest describing the
new bytes.

A worker killed between the two writes (a production RCA: the node was
terminated mid-upload) left a healthy object paired with the sidecar of the
bytes it replaced, and the retry's verified download reported it as corrupt
(non-retryable) and failed the run.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from unittest.mock import patch

import pytest

from application_sdk.storage import integrity
from application_sdk.storage.errors import StorageIntegrityError
from application_sdk.storage.ops import download_file, upload_bytes, upload_file

_KEY = "artifacts/apps/example/workflows/run-1/raw/column/part-0.parquet"
_OLD = b"pre-merge rows " * 64
_NEW = b"merged rows with key columns " * 64


class _WorkerKilled(BaseException):
    """Stands in for the process dying between the object PUT and the sidecar PUT."""


async def _killed_sidecar_write(*_args, **_kwargs):
    raise _WorkerKilled


async def test_interrupted_file_overwrite_does_not_leave_a_stale_digest(
    store, tmp_path: Path
) -> None:
    first = tmp_path / "first.parquet"
    first.write_bytes(_OLD)
    await upload_file(_KEY, local_path=first, store=store, normalize=False)

    second = tmp_path / "second.parquet"
    second.write_bytes(_NEW)
    with patch.object(integrity, "write_digest_sidecar", _killed_sidecar_write):
        with pytest.raises(_WorkerKilled):
            await upload_file(_KEY, local_path=second, store=store, normalize=False)

    recorded = await integrity.read_expected_digest(store, _KEY)
    assert recorded != hashlib.sha256(_OLD).hexdigest(), (
        "the sidecar still describes the bytes the interrupted overwrite replaced"
    )

    out = tmp_path / "downloaded.parquet"
    integrity_error = None
    try:
        await download_file(
            _KEY, local_path=out, store=store, normalize=False, verify=True
        )
    except StorageIntegrityError as exc:
        integrity_error = exc
    assert integrity_error is None, (
        "a healthy object was reported corrupt against the digest of the "
        f"bytes it replaced: {integrity_error}"
    )
    assert out.read_bytes() == _NEW


async def test_interrupted_bytes_overwrite_does_not_fail_the_next_verified_download(
    store, tmp_path: Path
) -> None:
    await upload_bytes(_KEY, _OLD, store=store, normalize=False)

    with patch.object(integrity, "write_digest_sidecar", _killed_sidecar_write):
        with pytest.raises(_WorkerKilled):
            await upload_bytes(_KEY, _NEW, store=store, normalize=False)

    out = tmp_path / "downloaded.parquet"
    integrity_error = None
    try:
        await download_file(
            _KEY, local_path=out, store=store, normalize=False, verify=True
        )
    except StorageIntegrityError as exc:
        integrity_error = exc
    assert integrity_error is None, (
        "a healthy object was reported corrupt against the digest of the "
        f"bytes it replaced: {integrity_error}"
    )
    assert out.read_bytes() == _NEW
