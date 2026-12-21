"""An overwrite removes the old digest sidecar before the object PUT.

Companion to ``test_interrupted_overwrite_sidecar.py``: the discard is
best-effort (a refused delete warns and the upload proceeds), and it happens
before the object write rather than after it.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from unittest.mock import patch

from application_sdk.storage import _ops_stream, integrity, ops
from application_sdk.storage.ops import upload_bytes, upload_file

_KEY = "artifacts/apps/example/workflows/run-1/raw/column/part-0.parquet"
_OLD = b"pre-merge rows " * 64
_NEW = b"merged rows with key columns " * 64


async def test_refused_sidecar_delete_warns_and_the_overwrite_still_lands(
    store, tmp_path: Path
) -> None:
    await upload_bytes(_KEY, _OLD, store=store, normalize=False)

    async def _denied(*_args, **_kwargs):
        raise PermissionError("delete denied")

    src = tmp_path / "new.parquet"
    src.write_bytes(_NEW)
    with (
        patch.object(ops.obstore, "delete_async", _denied),
        patch.object(integrity, "logger") as logger,
    ):
        digest = await upload_file(_KEY, local_path=src, store=store, normalize=False)

    assert digest == hashlib.sha256(_NEW).hexdigest()
    assert await integrity.read_expected_digest(store, _KEY) == digest
    warned_keys = [c.args[1] for c in logger.warning.call_args_list]
    assert _KEY in warned_keys, "a refused sidecar delete was not reported"


async def test_old_sidecar_is_gone_before_the_object_is_written(store) -> None:
    await upload_bytes(_KEY, _OLD, store=store, normalize=False)

    seen_at_put: list[str | None] = []
    real_open = _ops_stream.obstore.open_writer_async
    assert await integrity.read_expected_digest(store, _KEY) == (
        hashlib.sha256(_OLD).hexdigest()
    )

    def _spy_open(resolved, key, *args, **kwargs):
        # The object PUT opens its writer here, before any new byte is written.
        if key == _KEY:
            try:
                seen_at_put.append(
                    bytes(store.get(integrity.sidecar_key(_KEY)).bytes()).decode()
                )
            except FileNotFoundError:
                seen_at_put.append(None)
        return real_open(resolved, key, *args, **kwargs)

    with patch.object(_ops_stream.obstore, "open_writer_async", _spy_open):
        await upload_bytes(_KEY, _NEW, store=store, normalize=False)

    assert seen_at_put, "the object PUT was not observed"
    assert seen_at_put[0] is None, (
        "the previous digest was still recorded while the new bytes were written"
    )
    assert await integrity.read_expected_digest(store, _KEY) == (
        hashlib.sha256(_NEW).hexdigest()
    )
