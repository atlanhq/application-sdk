"""FND-6123: ``App.upload`` never writes at the bucket root.

An ``UploadInput.storage_path`` of ``""`` used to normalise to the bucket
root: an app whose config field defaults to ``""`` wrote its output outside
every run-scoped listing and cleanup. ``""`` is now unset and lands under the
run prefix; ``"/"`` (and the staging root) are refused before any store leg.
"""

from __future__ import annotations

from pathlib import Path
from unittest import mock

import pytest

from application_sdk._storage_keys import StorageRootKeyError
from application_sdk.app.base import App
from application_sdk.app.context import AppContext
from application_sdk.contracts.base import Input, Output
from application_sdk.contracts.storage import UploadInput
from application_sdk.errors.leaves import InvalidInputError
from application_sdk.storage.batch import list_keys
from application_sdk.storage.factory import create_memory_store


class _In(Input, allow_unbounded_fields=True):
    pass


class _Out(Output, allow_unbounded_fields=True):
    pass


class _UploadRootKeyApp(App):
    async def run(self, input: _In) -> _Out:
        return _Out()


def _app(store: object) -> App:
    app = _UploadRootKeyApp()
    app._context = AppContext(
        app_name=app._app_name,
        app_version="1",
        run_id="run-1",
        workflow_id="wf-1",
        _storage=store,  # type: ignore[arg-type]
    )
    return app


@pytest.fixture(autouse=True)
def _no_asset_validation():
    with mock.patch(
        "application_sdk.storage._app_tasks._warn_on_invalid_transformed_assets",
        new=mock.AsyncMock(),
    ):
        yield


@pytest.mark.parametrize("kind", ["file", "dir"])
async def test_empty_storage_path_lands_under_the_run_prefix(
    kind: str, tmp_path: Path
) -> None:
    if kind == "file":
        src = tmp_path / "a.json"
        src.write_text("{}")
    else:
        src = tmp_path / "out"
        src.mkdir()
        (src / "a.json").write_text("{}")
    store = create_memory_store()

    out = await _app(store).upload(UploadInput(local_path=str(src), storage_path=""))

    assert out.ref.storage_path
    assert out.ref.storage_path.strip("/") != ""
    keys = await list_keys("", store=store, normalize=False)
    assert keys
    # Every key sits under the run's own prefix, which carries the run ID.
    assert all("/run-1" in k or "run-1/" in k for k in keys), keys
    assert not any(k in ("a.json", "a.json.sha256", "") for k in keys), keys


async def test_root_storage_path_built_past_validation_is_still_refused(
    tmp_path: Path,
) -> None:
    """``model_construct`` skips the validator; the task guard still holds."""
    src = tmp_path / "a.json"
    src.write_text("{}")
    store = mock.Mock()
    inp = UploadInput.model_construct(local_path=str(src), storage_path="/")

    with mock.patch("application_sdk.storage._app_tasks._upload") as transfer:
        with pytest.raises(StorageRootKeyError) as info:
            await _app(store).upload(inp)

    assert isinstance(info.value, InvalidInputError)
    assert info.value.field == "storage_path"
    transfer.assert_not_called()
    assert store.mock_calls == []
