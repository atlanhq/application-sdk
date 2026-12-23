"""FND-6124: persist and materialize read ``storage_path`` the way upload and download do.

``persist_file_reference`` and ``materialize_file_reference`` used a ref's
``storage_path`` as given while ``transfer.upload`` and ``transfer.download``
normalised it. So ``/a/f.json`` was stored at ``a/f.json`` but handed on with
the slash; the documented ``./local/tmp/...`` staging form failed persist and
materialize outright; and ``a/f.json/`` put the data at ``a/f.json`` and its
sidecar at ``a/f.json/.sha256``. Every path now goes through the same
normaliser and the shared root-key guard.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from application_sdk import _env
from application_sdk._storage_keys import StorageRootKeyError
from application_sdk.contracts.types import FileReference, StorageTier
from application_sdk.storage.batch import list_keys
from application_sdk.storage.factory import create_memory_store
from application_sdk.storage.file_ref_sync import _materialize_key
from application_sdk.storage.ops import upload_bytes
from application_sdk.storage.reference import (
    materialize_file_reference,
    persist_file_reference,
)
from application_sdk.storage.transfer import download, upload

_KEY = "artifacts/x/f.json"
_PAYLOAD = b'{"a": 1}'

# Forms of one key. "STAGING" is resolved per test: the unit conftest points
# the staging root at a per-test directory.
_FILE_INPUTS = (_KEY, f"/{_KEY}", f"STAGING/{_KEY}", f"{_KEY}/")
# download() reads a trailing "/" as a request for a prefix, by contract, so
# the read side compares the forms that name the object itself.
_READ_INPUTS = (_KEY, f"/{_KEY}", f"STAGING/{_KEY}")
_ROOT_INPUTS = ("/", "//", "STAGING", "STAGING/")


def _resolve(value: str) -> str:
    return value.replace("STAGING", _env.temporary_path().rstrip("/"))


def _local_file(tmp_path: Path) -> Path:
    f = tmp_path / "f.json"
    f.write_bytes(_PAYLOAD)
    return f


async def _keys(store: object) -> list[str]:
    return sorted(await list_keys("", store=store, normalize=False))  # type: ignore[arg-type]


@pytest.mark.parametrize("storage_path", _FILE_INPUTS)
async def test_persist_and_upload_store_the_same_key(
    storage_path: str, tmp_path: Path
) -> None:
    local = _local_file(tmp_path)
    path = _resolve(storage_path)

    persist_store = create_memory_store()
    persisted = await persist_file_reference(
        persist_store,
        FileReference(
            local_path=str(local), storage_path=path, tier=StorageTier.PERSISTENT
        ),
    )
    upload_store = create_memory_store()
    uploaded = await upload(str(local), storage_path=path, store=upload_store)

    assert persisted.storage_path == _KEY
    assert uploaded.ref.storage_path == _KEY
    assert await _keys(persist_store) == [_KEY, f"{_KEY}.sha256"]
    assert await _keys(upload_store) == [_KEY, f"{_KEY}.sha256"]


@pytest.mark.parametrize("storage_path", _FILE_INPUTS)
async def test_persist_explicit_key_is_normalised_too(
    storage_path: str, tmp_path: Path
) -> None:
    store = create_memory_store()
    persisted = await persist_file_reference(
        store,
        FileReference(local_path=str(_local_file(tmp_path))),
        key=_resolve(storage_path),
    )
    assert persisted.storage_path == _KEY
    assert await _keys(store) == [_KEY, f"{_KEY}.sha256"]


@pytest.mark.parametrize("storage_path", _READ_INPUTS)
async def test_materialize_and_download_read_the_same_key(
    storage_path: str, tmp_path: Path
) -> None:
    store = create_memory_store()
    await upload(str(_local_file(tmp_path)), storage_path=_KEY, store=store)
    path = _resolve(storage_path)

    materialized = await materialize_file_reference(
        store,
        FileReference(storage_path=path, is_durable=True),
        local_dir=str(tmp_path / "m"),
    )
    downloaded = await download(path, str(tmp_path / "d.json"), store=store)

    assert materialized.storage_path == _KEY
    assert downloaded.ref.storage_path == _KEY
    assert materialized.local_path is not None
    assert Path(materialized.local_path).read_bytes() == _PAYLOAD
    assert downloaded.ref.local_path is not None
    assert Path(downloaded.ref.local_path).read_bytes() == _PAYLOAD


async def test_materialize_trailing_slash_on_a_single_file(tmp_path: Path) -> None:
    """A single object named with a trailing "/" checks ``{key}.sha256``."""
    store = create_memory_store()
    await upload(str(_local_file(tmp_path)), storage_path=_KEY, store=store)

    out = await materialize_file_reference(
        store,
        FileReference(storage_path=f"{_KEY}/", is_durable=True),
        local_dir=str(tmp_path / "m"),
    )

    assert out.storage_path == _KEY
    assert out.local_path is not None
    assert Path(out.local_path).read_bytes() == _PAYLOAD


@pytest.mark.parametrize("pin", ["artifacts/x/dir", "/artifacts/x/dir/"])
async def test_persist_directory_pin_matches_upload(pin: str, tmp_path: Path) -> None:
    src = tmp_path / "dir"
    src.mkdir()
    (src / "a.json").write_bytes(_PAYLOAD)

    persisted = await persist_file_reference(
        create_memory_store(),
        FileReference(
            local_path=str(src), storage_path=pin, tier=StorageTier.PERSISTENT
        ),
    )
    uploaded = await upload(str(src), storage_path=pin, store=create_memory_store())

    assert persisted.storage_path == "artifacts/x/dir/"
    assert uploaded.ref.storage_path == "artifacts/x/dir/"


@pytest.mark.parametrize("kind", ["file", "dir"])
@pytest.mark.parametrize("storage_path", _ROOT_INPUTS)
async def test_persist_refuses_a_root_pin(
    kind: str, storage_path: str, tmp_path: Path
) -> None:
    if kind == "file":
        local = _local_file(tmp_path)
    else:
        local = tmp_path / "dir"
        local.mkdir()
        (local / "a.json").write_bytes(_PAYLOAD)
    store = create_memory_store()

    with pytest.raises(StorageRootKeyError) as info:
        await persist_file_reference(
            store,
            FileReference(local_path=str(local), storage_path=_resolve(storage_path)),
        )

    assert info.value.field == "storage_path"
    assert await _keys(store) == []


@pytest.mark.parametrize("storage_path", ("", *_ROOT_INPUTS))
async def test_materialize_refuses_a_root_ref(
    storage_path: str, tmp_path: Path
) -> None:
    store = create_memory_store()
    await upload_bytes(_KEY, _PAYLOAD, store=store)

    with pytest.raises(StorageRootKeyError):
        await materialize_file_reference(
            store,
            FileReference(storage_path=_resolve(storage_path), is_durable=True),
            local_dir=str(tmp_path / "m"),
        )

    assert not (tmp_path / "m").exists() or not any((tmp_path / "m").iterdir())


@pytest.mark.parametrize("storage_path", ("", None))
async def test_persist_unset_pin_still_generates_a_key(
    storage_path: str | None, tmp_path: Path
) -> None:
    persisted = await persist_file_reference(
        create_memory_store(),
        FileReference(local_path=str(_local_file(tmp_path)), storage_path=storage_path),
    )
    assert persisted.storage_path


def test_materialize_dedup_key_is_canonical() -> None:
    forms = {
        _materialize_key(FileReference(storage_path=_resolve(p), is_durable=True))
        for p in _READ_INPUTS
    }
    assert len(forms) == 1
    # A directory prefix and the bare key are not merged.
    assert _materialize_key(
        FileReference(storage_path=f"{_KEY}/", is_durable=True)
    ) != _materialize_key(FileReference(storage_path=_KEY, is_durable=True))
