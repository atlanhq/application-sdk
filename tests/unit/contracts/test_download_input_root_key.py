"""FND-6122: ``DownloadInput`` refuses a source that names the store root.

A ``storage_path`` (or, when it is empty, a ``ref.storage_path``) of ``"/"``
or the staging root normalises to ``""``: as a prefix, the whole bucket.
Giving no source at all still builds — ``App.download`` refuses that — so
``DownloadInput()`` stays a valid default.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from application_sdk import _env
from application_sdk.contracts.storage import DownloadInput
from application_sdk.contracts.types import FileReference

# The unit conftest points the staging root at a per-test directory, so the
# staging-root forms are resolved inside the test, not at collection.
_SET_BUT_ROOT = ("/", "//", "STAGING", "STAGING/")


def _resolve(value: str) -> str:
    return value.replace("STAGING", _env.temporary_path().rstrip("/"))


@pytest.mark.parametrize("storage_path", _SET_BUT_ROOT)
def test_root_storage_path_is_refused(storage_path: str) -> None:
    with pytest.raises(ValidationError, match="store root"):
        DownloadInput(storage_path=_resolve(storage_path))


@pytest.mark.parametrize("storage_path", _SET_BUT_ROOT)
def test_root_ref_storage_path_is_refused(storage_path: str) -> None:
    ref = FileReference(local_path="/tmp/x", storage_path=_resolve(storage_path))
    with pytest.raises(ValidationError, match="store root"):
        DownloadInput(ref=ref)


def test_explicit_storage_path_overrides_a_root_ref() -> None:
    """``storage_path`` takes precedence, so a root ref is never read."""
    ref = FileReference(local_path="/tmp/x", storage_path="/")
    inp = DownloadInput(storage_path="artifacts/x", ref=ref)
    assert inp.storage_path == "artifacts/x"


@pytest.mark.parametrize(
    "inp",
    [
        DownloadInput(),
        DownloadInput(ref=FileReference(local_path="/tmp/x")),
    ],
    ids=["bare", "ephemeral-ref"],
)
def test_no_source_still_builds(inp: DownloadInput) -> None:
    # Refused by App.download, not here (tests/unit/app/test_download_root_key.py).
    assert not inp.storage_path


def test_a_real_source_builds() -> None:
    assert DownloadInput(storage_path="artifacts/x/").storage_path == "artifacts/x/"
    ref = FileReference(storage_path="artifacts/x.json")
    assert DownloadInput(ref=ref).ref == ref
