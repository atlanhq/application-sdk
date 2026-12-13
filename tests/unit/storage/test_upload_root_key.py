"""FND-6123: ``transfer.upload`` never writes at the bucket root.

``storage_path`` of ``""``, ``"/"`` or the staging root (``./local/tmp``) all
normalised to ``""``. A directory then landed its files at the root of the
shared bucket and a single file landed at key ``""``, both reported as a
successful upload. ``""`` now means unset, as on download and persist, so the
upload lands under the run prefix; a set value that names the root is refused
by the shared root-key guard before the store is touched.
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest import mock

import pytest

from application_sdk import _env
from application_sdk._storage_keys import StorageRootKeyError
from application_sdk.storage.batch import list_keys
from application_sdk.storage.factory import create_memory_store
from application_sdk.storage.ops import normalize_key
from application_sdk.storage.transfer import _derive_target_key, upload

_APP_PREFIX = "artifacts/apps/x/run1"

# Set, but normalising to the root. Staging-root forms are resolved inside the
# test: the unit conftest points the staging root at a per-test directory.
_SET_BUT_ROOT = ("/", "//", "STAGING", "STAGING/", "ABS_STAGING")


def _resolve(value: str) -> str:
    staging = _env.temporary_path().rstrip("/")
    if value == "ABS_STAGING":
        return os.path.abspath(staging)
    return value.replace("STAGING", staging)


def _source(tmp_path: Path, kind: str) -> Path:
    if kind == "file":
        f = tmp_path / "a.json"
        f.write_text("{}")
        return f
    d = tmp_path / "out"
    d.mkdir()
    (d / "a.json").write_text("{}")
    return d


async def _data_keys(store: object) -> list[str]:
    keys = await list_keys("", store=store, normalize=False)  # type: ignore[arg-type]
    return [k for k in keys if not k.endswith(".sha256")]


@pytest.mark.parametrize("kind", ["file", "dir"])
class TestEmptyStoragePathIsUnset:
    async def test_lands_under_the_app_prefix(self, kind: str, tmp_path: Path) -> None:
        store = create_memory_store()
        src = _source(tmp_path, kind)

        out = await upload(
            str(src), storage_path="", store=store, _app_prefix=_APP_PREFIX
        )

        assert out.ref.storage_path.startswith(f"{_APP_PREFIX}/") or (
            out.ref.storage_path == _APP_PREFIX
        )
        data = await _data_keys(store)
        assert data
        assert all(k.startswith(f"{_APP_PREFIX}/") for k in data), data

    async def test_same_as_none(self, kind: str, tmp_path: Path) -> None:
        src = _source(tmp_path, kind)
        empty = await upload(
            str(src),
            storage_path="",
            store=create_memory_store(),
            _app_prefix=_APP_PREFIX,
        )
        unset = await upload(
            str(src),
            storage_path=None,
            store=create_memory_store(),
            _app_prefix=_APP_PREFIX,
        )
        assert empty.ref.storage_path == unset.ref.storage_path


@pytest.mark.parametrize("kind", ["file", "dir"])
@pytest.mark.parametrize("storage_path", _SET_BUT_ROOT)
async def test_root_storage_path_is_refused_and_writes_nothing(
    kind: str, storage_path: str, tmp_path: Path
) -> None:
    store = create_memory_store()
    src = _source(tmp_path, kind)

    with pytest.raises(StorageRootKeyError) as info:
        await upload(
            str(src),
            storage_path=_resolve(storage_path),
            store=store,
            _app_prefix=_APP_PREFIX,
        )

    assert info.value.field == "storage_path"
    assert await list_keys("", store=store, normalize=False) == []


async def test_root_storage_path_refused_before_store_is_resolved(
    tmp_path: Path,
) -> None:
    src = _source(tmp_path, "file")
    with mock.patch("application_sdk.storage.ops._resolve_store") as resolve:
        with pytest.raises(StorageRootKeyError):
            await upload(str(src), storage_path="/", store=mock.Mock())
    resolve.assert_not_called()


async def test_nameless_directory_without_prefix_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``"."`` has no basename: with no prefix it used to derive the root."""
    (tmp_path / "a.json").write_text("{}")
    monkeypatch.chdir(tmp_path)
    store = create_memory_store()

    with pytest.raises(StorageRootKeyError):
        await upload(".", store=store)

    assert await list_keys("", store=store, normalize=False) == []


@pytest.mark.parametrize("kind", ["file", "dir"])
async def test_a_real_storage_path_still_wins(kind: str, tmp_path: Path) -> None:
    store = create_memory_store()
    src = _source(tmp_path, kind)

    out = await upload(
        str(src), storage_path="custom/dest", store=store, _app_prefix=_APP_PREFIX
    )

    assert out.ref.storage_path.strip("/") == "custom/dest"
    data = await _data_keys(store)
    assert data and all(k.startswith("custom/dest") for k in data), data


class TestDeriveTargetKey:
    @pytest.mark.parametrize("storage_path", [None, ""])
    def test_unset_falls_through_to_the_app_prefix(
        self, storage_path: str | None
    ) -> None:
        assert (
            _derive_target_key(storage_path, _APP_PREFIX, None, "a.json", normalize_key)
            == f"{_APP_PREFIX}/a.json"
        )
