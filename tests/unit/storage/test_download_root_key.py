"""FND-6122: ``transfer.download`` refuses the store root.

``""``, ``"/"`` and the staging root (``./local/tmp``) all normalise to ``""``.
As a prefix that listed every object of every app in the bucket and pulled it
onto the worker disk, then handed it on as a valid ref. The shared root-key
guard (:func:`require_non_root_key`) now refuses them before any store is
resolved.
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest import mock

import pytest

from application_sdk import _env
from application_sdk._storage_keys import (
    StorageRootKeyError,
    require_non_root_key,
)
from application_sdk.errors.leaves import InvalidInputValueError
from application_sdk.storage.batch import list_keys
from application_sdk.storage.factory import create_memory_store
from application_sdk.storage.ops import _put
from application_sdk.storage.transfer import download

# Keys under several apps' prefixes and outside any of them, as in the probe
# the issue measured: a root download returned all three.
_KEYS = (
    "artifacts/apps/a/workflows/wf/run/part-0.json",
    "persistent-artifacts/apps/b/state.json",
    "other/x.json",
)


# Staging-root forms are resolved inside the test: the unit conftest points
# the staging root at a per-test directory, so it is not known at collection.
_ROOT_LIKE = ("", "/", "//", "STAGING", "STAGING/", "ABS_STAGING")


def _resolve(value: str) -> str:
    staging = _env.temporary_path().rstrip("/")
    if value == "ABS_STAGING":
        return os.path.abspath(staging)
    return value.replace("STAGING", staging)


class TestRequireNonRootKey:
    @pytest.mark.parametrize("value", [None, *_ROOT_LIKE])
    def test_refuses_root(self, value: str | None) -> None:
        with pytest.raises(StorageRootKeyError) as info:
            require_non_root_key(
                None if value is None else _resolve(value), field="storage_path"
            )
        assert info.value.field == "storage_path"

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("artifacts/x", "artifacts/x"),
            ("/artifacts/x/", "artifacts/x"),
            ("a\\b", "a/b"),
        ],
    )
    def test_returns_the_normalised_key(self, value: str, expected: str) -> None:
        assert require_non_root_key(value, field="k") == expected

    def test_staging_path_below_the_root_passes(self) -> None:
        staged = os.path.join(_env.temporary_path(), "artifacts", "x")
        assert require_non_root_key(staged, field="k") == "artifacts/x"

    def test_is_a_typed_value_error(self) -> None:
        # A ValueError, so a pydantic validator calling the guard reports a
        # validation error; an InvalidInputValueError, so it carries the
        # INVALID_INPUT envelope.
        assert issubclass(StorageRootKeyError, InvalidInputValueError)
        assert issubclass(StorageRootKeyError, ValueError)
        assert StorageRootKeyError.code == "INVALID_INPUT_STORAGE_ROOT_KEY"

    def test_value_is_not_in_the_message(self) -> None:
        with pytest.raises(StorageRootKeyError) as info:
            require_non_root_key("/", field="storage_path")
        assert "'/'" not in str(info.value)


class TestDownloadRefusesRoot:
    @pytest.mark.parametrize("storage_path", _ROOT_LIKE)
    async def test_root_download_raises_and_copies_nothing(
        self, storage_path: str, tmp_path: Path
    ) -> None:
        store = create_memory_store()
        for key in _KEYS:
            await _put(key, b"{}", store)
        dest = tmp_path / "dest"

        with pytest.raises(StorageRootKeyError):
            await download(_resolve(storage_path), str(dest), store=store)

        assert not dest.exists()
        assert sorted(await list_keys("", store=store, normalize=False)) == sorted(
            _KEYS
        )

    async def test_refused_before_the_store_is_touched(self) -> None:
        store = mock.Mock()
        with mock.patch("application_sdk.storage.ops._resolve_store") as resolve:
            with pytest.raises(StorageRootKeyError):
                await download("/", store=store)
        resolve.assert_not_called()
        assert store.mock_calls == []

    async def test_a_real_prefix_still_downloads(self, tmp_path: Path) -> None:
        store = create_memory_store()
        for key in _KEYS:
            await _put(key, b"{}", store)

        dl = await download("other/", str(tmp_path / "dest"), store=store)

        assert dl.ref.file_count == 1
        assert dl.ref.storage_path == "other/"
