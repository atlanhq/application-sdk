"""The storage API takes one positional argument; the rest are keywords.

A key and a local path are both ``str``, so ``upload_file(local_path, key)``
type-checks and can upload the wrong file without an error. The rule: at most
one positional ``str``/``Path`` parameter per public function, and ``store`` is
always a keyword. Until v4.0.0 the old positional calls still work and emit a
``DeprecationWarning`` (``application_sdk.storage._positional``).
"""

from __future__ import annotations

import importlib
import inspect
import pkgutil
import re
import warnings
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from obstore.store import MemoryStore

import application_sdk.storage as storage
from application_sdk.storage import batch, file_ref_sync, integrity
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

    async def test_payload_stays_positional_without_warning(
        self, store: MemoryStore
    ) -> None:
        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            await storage.upload_bytes("k/x", b"x", store=store)
            await storage.put_json("k/j.json", {"a": 1}, store=store)
        assert await storage.exists("k/j.json", store=store)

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

    async def test_deprecated_alias_warns_at_the_caller(
        self, store: MemoryStore
    ) -> None:
        """Both warnings name the caller's line, not a wrapper's.

        ``upload_file_from_bytes`` also carries ``@deprecated``: an extra wrapper
        frame that a fixed stack level must not count twice.
        """
        with pytest.warns(DeprecationWarning) as caught:
            await batch.upload_file_from_bytes("k/b", b"b", store)
        messages = [str(w.message) for w in caught]
        assert any("store passed positionally" in m for m in messages), messages
        assert any("upload_bytes" in m for m in messages), messages
        assert {w.filename for w in caught} == {__file__}


def _decorated() -> list[tuple[str, Callable[..., object]]]:
    candidates = [*_public_callables(), *_STORE_FIRST.items()]
    return [(n, f) for n, f in candidates if hasattr(f, POSITIONAL_LIMIT_ATTR)]


def _decorated_in_storage_modules() -> set[str]:
    found: set[str] = set()
    for info in pkgutil.walk_packages(storage.__path__, "application_sdk.storage."):
        module = importlib.import_module(info.name)
        for obj in vars(module).values():
            members = vars(obj).values() if inspect.isclass(obj) else [obj]
            found.update(
                m.__qualname__ for m in members if hasattr(m, POSITIONAL_LIMIT_ATTR)
            )
    return found


def test_every_decorated_function_is_scanned() -> None:
    """Guard the guard: the async check below sees every decorated function."""
    scanned = {fn.__qualname__ for _, fn in _decorated()}
    assert scanned == _decorated_in_storage_modules()


@pytest.mark.parametrize(
    ("name", "fn"), _decorated(), ids=lambda v: v if isinstance(v, str) else ""
)
def test_decorated_async_function_stays_a_coroutine_function(
    name: str, fn: Callable[..., object]
) -> None:
    """``inspect.iscoroutinefunction`` sees through the decorator, on 3.11 too.

    Callers branch on it to decide whether to await, so the decorator must not
    turn a public async API into a function that looks synchronous.
    """
    assert inspect.iscoroutinefunction(inspect.unwrap(fn)), name
    assert inspect.iscoroutinefunction(fn), name
