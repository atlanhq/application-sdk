"""The storage API takes one positional argument; the rest are keywords.

A key and a local path are both ``str``, so ``upload_file(local_path, key)``
type-checks and can upload the wrong file without an error. The rule: at most
one positional ``str``/``Path`` parameter per public function, and ``store`` is
always a keyword. Until v4.0.0 the old positional calls still work and emit a
``DeprecationWarning`` (``application_sdk.storage._positional``).
"""

from __future__ import annotations

import inspect
import re
import warnings
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from obstore.store import MemoryStore

import application_sdk.storage as storage
from application_sdk.storage import file_ref_sync, integrity
from application_sdk.storage._positional import POSITIONAL_LIMIT_ATTR
from application_sdk.storage.cloud import CloudStore
from application_sdk.storage.ops import download_file, upload_file

_PATHLIKE = re.compile(r"\b(str|Path)\b")
_POSITIONAL = (
    inspect.Parameter.POSITIONAL_ONLY,
    inspect.Parameter.POSITIONAL_OR_KEYWORD,
)

#: Public helpers outside ``__all__`` whose ``store`` comes first: the rule
#: for them is one positional ``str`` after the store.
_STORE_FIRST = {
    "integrity.write_digest_sidecar": integrity.write_digest_sidecar,
    "file_ref_sync.persist_file_refs": file_ref_sync.persist_file_refs,
}


def _public_callables() -> Iterator[tuple[str, Callable[..., object]]]:
    for name in storage.__all__:
        obj = getattr(storage, name)
        if inspect.isfunction(obj):
            yield name, obj
        elif inspect.isclass(obj) and obj.__module__.startswith("application_sdk"):
            for attr, member in vars(obj).items():
                if not attr.startswith("_") and inspect.isfunction(member):
                    yield f"{name}.{attr}", member


def _positional_params(fn: Callable[..., object]) -> list[inspect.Parameter]:
    """The parameters *fn* accepts positionally once the deprecation ends."""
    params = [
        p for p in inspect.signature(fn).parameters.values() if p.kind in _POSITIONAL
    ]
    limit = getattr(fn, POSITIONAL_LIMIT_ATTR, len(params))
    return [p for p in params[:limit] if p.name != "self"]


def _pathlike(param: inspect.Parameter) -> bool:
    return bool(_PATHLIKE.search(str(param.annotation)))


@pytest.mark.parametrize(
    ("name", "fn"),
    list(_public_callables()),
    ids=lambda v: v if isinstance(v, str) else "",
)
def test_public_function_takes_at_most_one_positional_str(
    name: str, fn: Callable[..., object]
) -> None:
    pathlike = [p.name for p in _positional_params(fn) if _pathlike(p)]
    assert len(pathlike) <= 1, f"{name} takes {pathlike} positionally"


@pytest.mark.parametrize(
    ("name", "fn"),
    list(_public_callables()),
    ids=lambda v: v if isinstance(v, str) else "",
)
def test_store_is_keyword_only(name: str, fn: Callable[..., object]) -> None:
    positional = [p.name for p in _positional_params(fn)]
    assert "store" not in positional, f"{name} takes store positionally"


@pytest.mark.parametrize(("name", "fn"), list(_STORE_FIRST.items()))
def test_store_first_helper_takes_one_positional_str(
    name: str, fn: Callable[..., object]
) -> None:
    params = _positional_params(fn)
    assert params[0].name == "store"
    pathlike = [p.name for p in params[1:] if _pathlike(p)]
    assert len(pathlike) <= 1, f"{name} takes {pathlike} positionally"


def test_the_rule_covers_the_endpoint_pairs() -> None:
    """Guard the guard: the functions the rule exists for are in the scan."""
    scanned = dict(_public_callables())
    for name in ("upload_file", "download_file", "CloudStore.upload", "upload_prefix"):
        assert name in scanned


class TestPositionalCallsStillWork:
    async def test_keyword_call_does_not_warn(
        self, store: MemoryStore, tmp_path: Path
    ) -> None:
        local = tmp_path / "a.txt"
        local.write_bytes(b"hello")
        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            await upload_file("k/a.txt", local_path=local, store=store)
            await download_file("k/a.txt", local_path=tmp_path / "b.txt", store=store)
        assert (tmp_path / "b.txt").read_bytes() == b"hello"

    async def test_positional_upload_warns_names_the_parameters_and_uploads(
        self, store: MemoryStore, tmp_path: Path
    ) -> None:
        local = tmp_path / "a.txt"
        local.write_bytes(b"hello")
        with pytest.warns(DeprecationWarning, match="local_path, store") as caught:
            await upload_file("k/a.txt", local, store)
        assert caught[0].filename == __file__
        assert "4.0.0" in str(caught[0].message)
        assert await storage.exists("k/a.txt", store=store)

    async def test_positional_store_warns(self, store: MemoryStore) -> None:
        await storage.upload_bytes("k/x", b"x", store=store)
        with pytest.warns(DeprecationWarning, match=r"exists\(\) with store"):
            assert await storage.exists("k/x", store)

    async def test_cloud_store_upload_positional_key_warns(
        self, tmp_path: Path
    ) -> None:
        cloud = CloudStore(MemoryStore(), provider="memory")
        local = tmp_path / "a.txt"
        local.write_bytes(b"hello")
        with pytest.warns(DeprecationWarning, match=r"CloudStore.upload\(\) with key"):
            assert await cloud.upload(local, "k/a.txt") == 5
        assert await cloud.get_bytes("k/a.txt") == b"hello"
