"""FND-6122: ``App.download`` with no source raises instead of reading the bucket.

An ephemeral ref (``storage_path`` ``None``) or a bare ``DownloadInput``
resolved to ``""``, which ``transfer.download`` listed as the prefix ``"/"``:
every object of every app, pulled onto the worker disk and returned as a valid
ref. It is now a typed input error, raised before the store is touched.
"""

from __future__ import annotations

from unittest import mock

import pytest

from application_sdk._storage_keys import StorageRootKeyError
from application_sdk.app.base import App
from application_sdk.app.context import AppContext
from application_sdk.contracts.base import Input, Output
from application_sdk.contracts.storage import DownloadInput
from application_sdk.contracts.types import FileReference
from application_sdk.errors.leaves import InvalidInputError


class _In(Input, allow_unbounded_fields=True):
    pass


class _Out(Output, allow_unbounded_fields=True):
    pass


class _DownloadApp(App):
    async def run(self, input: _In) -> _Out:
        return _Out()


def _app(store: object) -> App:
    app = _DownloadApp()
    app._context = AppContext(
        app_name=app._app_name,
        app_version="1",
        run_id="run-1",
        _storage=store,  # type: ignore[arg-type]
    )
    return app


@pytest.mark.parametrize(
    "inp",
    [
        DownloadInput(ref=FileReference(local_path="/tmp/never-persisted")),
        DownloadInput(),
    ],
    ids=["ephemeral-ref", "no-source"],
)
async def test_no_source_raises_typed_input_error_store_untouched(
    inp: DownloadInput,
) -> None:
    store = mock.Mock()
    with mock.patch("application_sdk.storage._app_tasks._download") as transfer:
        with pytest.raises(StorageRootKeyError) as info:
            await _app(store).download(inp)

    assert isinstance(info.value, InvalidInputError)
    assert info.value.field == "storage_path"
    transfer.assert_not_called()
    assert store.mock_calls == []


async def test_root_source_built_past_validation_is_still_refused() -> None:
    """``model_construct`` skips the validator; the task guard still holds."""
    store = mock.Mock()
    inp = DownloadInput.model_construct(storage_path="/")
    with pytest.raises(StorageRootKeyError):
        await _app(store).download(inp)
    assert store.mock_calls == []
