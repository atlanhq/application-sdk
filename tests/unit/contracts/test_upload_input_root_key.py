"""FND-6123: ``UploadInput`` refuses a ``storage_path`` that names the store root.

``"/"`` and the staging root normalise to ``""``, the root of the bucket. An
empty ``storage_path`` is unset, as on ``DownloadInput``, and still builds.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from application_sdk import _env
from application_sdk.contracts.storage import UploadInput

_SET_BUT_ROOT = ("/", "//", "STAGING", "STAGING/")


def _resolve(value: str) -> str:
    return value.replace("STAGING", _env.temporary_path().rstrip("/"))


@pytest.mark.parametrize("storage_path", _SET_BUT_ROOT)
def test_root_storage_path_is_refused(storage_path: str) -> None:
    with pytest.raises(ValidationError, match="store root"):
        UploadInput(local_path="/x", storage_path=_resolve(storage_path))


@pytest.mark.parametrize("storage_path", [None, ""])
def test_unset_storage_path_builds(storage_path: str | None) -> None:
    assert UploadInput(local_path="/x", storage_path=storage_path).storage_path == (
        storage_path
    )


def test_real_storage_path_is_kept_as_given() -> None:
    assert UploadInput(storage_path="/custom/dest/").storage_path == "/custom/dest/"
