"""FND-6120: run cleanup refuses a TRANSIENT ref that names the store root.

``transfer.upload`` and ``App.download`` put ``storage_path="/"`` on a ref made
from the store root, keeping the caller's tier. ``cleanup_storage`` read such a
TRANSIENT ref as a directory ref and listed the prefix ``"/"``: every key of
every app in the deployment store, all deleted except the protected prefixes.
The sweep now refuses a root path, counts one skip, and deletes nothing.
"""

from __future__ import annotations

from typing import Any
from unittest import mock

import pytest

from application_sdk.app.base import App, TaskStateAccessor, _app_state, _app_state_lock
from application_sdk.app.context import AppContext
from application_sdk.constants import PROTECTED_STORAGE_PREFIXES, TRACKED_FILE_REFS_KEY
from application_sdk.contracts.base import Input, Output
from application_sdk.contracts.cleanup import StorageCleanupInput
from application_sdk.contracts.types import FileReference, StorageTier
from application_sdk.storage._app_tasks import _resolve_store, _StorageSweep
from application_sdk.storage.factory import create_memory_store
from application_sdk.storage.ops import _put, exists

_RUN = ("wf-root", "run-root")

# Two apps' run keys, their state, and a protected key: what a shared
# deployment bucket holds.
_KEYS = (
    "artifacts/apps/app-a/workflows/wf-1/run-1/out/part-0.json",
    "artifacts/apps/app-b/workflows/wf-2/run-2/out/part-0.json",
    "artifacts/apps/app-b/workflows/wf-2/run-2/out/part-0.json.sha256",
    "state/app-a/marker.json",
    "file_refs/abc123.parquet",
    "persistent-artifacts/apps/app-a/credentials/c1/config.json",
)

# "./local/tmp/" is the production staging root; the tests that use it pin
# TEMPORARY_PATH back to it (the unit conftest redirects it per test).
_ROOT_PATHS = ["/", "//", "./local/tmp/"]


class _In(Input, allow_unbounded_fields=True):
    pass


class _Out(Output, allow_unbounded_fields=True):
    pass


class _RootRefCleanupApp(App):
    async def run(self, input: _In) -> _Out:
        return _Out()


async def _populated_store() -> Any:
    store = create_memory_store()
    for key in _KEYS:
        await _put(key, b"x", store)
    return store


async def _all_keys(store: Any) -> list[str]:
    """The seeded keys still in *store* (listing the root is what is under test)."""
    return sorted([k for k in _KEYS if await exists(k, store=store, normalize=False)])


def _sweep(store: Any) -> _StorageSweep:
    return _StorageSweep(
        store=store,
        resolved=_resolve_store(store),
        protected=PROTECTED_STORAGE_PREFIXES,
    )


@pytest.mark.parametrize("path", _ROOT_PATHS)
@pytest.mark.usefixtures("production_temporary_path")
async def test_delete_tracked_refuses_a_root_ref(path: str) -> None:
    store = await _populated_store()
    sweep = _sweep(store)

    await sweep.delete_tracked(
        FileReference(storage_path=path, tier=StorageTier.TRANSIENT)
    )

    assert await _all_keys(store) == sorted(_KEYS)
    assert (sweep.deleted, sweep.skipped, sweep.errors) == (0, 1, 0)


@pytest.mark.parametrize("prefix", ["", *_ROOT_PATHS])
@pytest.mark.usefixtures("production_temporary_path")
async def test_delete_listing_refuses_the_root_prefix(prefix: str) -> None:
    store = await _populated_store()
    sweep = _sweep(store)

    aliased = await sweep.delete_listing(prefix, spare_durable=False)

    assert aliased == 0
    assert await _all_keys(store) == sorted(_KEYS)
    assert (sweep.deleted, sweep.skipped, sweep.errors) == (0, 1, 0)


async def test_cleanup_storage_leaves_the_store_untouched_for_root_refs() -> None:
    """End to end: a run whose tracked refs include root refs deletes only its own key."""
    store = await _populated_store()
    own = "file_refs/abc123.parquet"
    refs = [
        FileReference(storage_path="/", tier=StorageTier.TRANSIENT),
        FileReference(storage_path="//", tier=StorageTier.TRANSIENT),
        FileReference(storage_path=own, tier=StorageTier.TRANSIENT),
    ]
    app = _RootRefCleanupApp()
    app._context = AppContext(
        app_name="test", app_version="0.1.0", run_id="r1", _storage=store
    )
    try:
        with mock.patch("application_sdk.app.base._current_run_key", return_value=_RUN):
            TaskStateAccessor().set(TRACKED_FILE_REFS_KEY, refs)
            result = await app.cleanup_storage(StorageCleanupInput())
    finally:
        with _app_state_lock:
            _app_state.pop(_RUN, None)

    assert await _all_keys(store) == sorted(k for k in _KEYS if k != own)
    # The run's own key is deleted; its missing .sha256 sidecar delete is a
    # no-op on the memory store. Each root ref is one skip.
    assert result.skipped_count == 2
    assert result.error_count == 0


async def test_a_durable_root_ref_is_still_a_plain_skip() -> None:
    """A RETAINED root ref was never deleted; it stays one skip, nothing more."""
    store = await _populated_store()
    sweep = _sweep(store)

    await sweep.delete_tracked(
        FileReference(storage_path="/", tier=StorageTier.RETAINED)
    )

    assert await _all_keys(store) == sorted(_KEYS)
    assert (sweep.deleted, sweep.skipped, sweep.errors) == (0, 1, 0)
