"""Every public storage function that takes a concurrency or chunk-size
parameter honours the deployment's setting when the caller leaves it unset.

``ATLAN_MAX_CONCURRENT_STORAGE_TRANSFERS``, ``ATLAN_FILE_REF_CHUNK_SIZE_BYTES``
and ``ATLAN_FILE_REF_CHUNK_CONCURRENCY`` are read through
``application_sdk.storage._settings`` at call time, so an operator who lowers
them to cap memory or egress caps every entry point, not only the FileReference
hand-offs. Each case sets the values through the override the readers honour
(``application_sdk.constants``), calls the public function with the parameter
left out, and asserts the value the engine underneath it received.
"""

from __future__ import annotations

import importlib
import inspect
import pkgutil
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from obstore.store import MemoryStore

import application_sdk.constants as constants
import application_sdk.storage as storage_pkg
from application_sdk.storage import batch, chunked, cloud, reference, transfer
from application_sdk.storage.cloud import CloudStore

_TRANSFERS = 7
_CHUNK_SIZE = 8 * 1024 * 1024
_CHUNK_CONCURRENCY = 3

#: The parameters whose default the deployment's settings own.
_SETTING_PARAMS = frozenset(
    {"max_concurrency", "chunk_size_bytes", "max_concurrent_chunks"}
)


class _Captured(Exception):
    """Raised by a spy once it has recorded what it was handed."""


@pytest.fixture(autouse=True)
def _settings_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(constants, "MAX_CONCURRENT_STORAGE_TRANSFERS", _TRANSFERS)
    monkeypatch.setattr(constants, "FILE_REF_CHUNK_SIZE_BYTES", _CHUNK_SIZE)
    monkeypatch.setattr(constants, "FILE_REF_CHUNK_CONCURRENCY", _CHUNK_CONCURRENCY)


def _spy(seen: dict[str, Any]) -> Callable[..., Awaitable[Any]]:
    async def _record(*_args: Any, **kwargs: Any) -> Any:
        seen.update({k: v for k, v in kwargs.items() if k in _SETTING_PARAMS})
        raise _Captured

    return _record


async def _download_prefix(mp: pytest.MonkeyPatch, tmp: Path, seen: dict) -> None:
    async def _no_objects(*_a: Any, **_k: Any) -> list:
        return []

    mp.setattr(batch, "list_data_objects", _no_objects)
    mp.setattr(batch, "_download_listed", _spy(seen))
    await batch.download_prefix("p", local_dir=tmp, store=MemoryStore())


async def _upload_prefix(mp: pytest.MonkeyPatch, tmp: Path, seen: dict) -> None:
    mp.setattr(batch, "_upload_tree", _spy(seen))
    await batch.upload_prefix(tmp, prefix="p", store=MemoryStore())


async def _transfer_upload(mp: pytest.MonkeyPatch, tmp: Path, seen: dict) -> None:
    (tmp / "f.txt").write_text("x")
    mp.setattr(reference, "_persist_directory", _spy(seen))
    await transfer.upload(str(tmp), "p", store=MemoryStore())


async def _cloud_download(mp: pytest.MonkeyPatch, tmp: Path, seen: dict) -> None:
    async def _record(
        _self: CloudStore, _prefix: str, _out: Path, _sf: object, max_concurrency: int
    ) -> list[Path]:
        seen["max_concurrency"] = max_concurrency
        raise _Captured

    mp.setattr(CloudStore, "_download_prefix", _record)
    await CloudStore(MemoryStore()).download(output_dir=tmp, prefix="p")


async def _cloud_upload_dir(mp: pytest.MonkeyPatch, tmp: Path, seen: dict) -> None:
    mp.setattr(cloud, "_upload_tree", _spy(seen))
    await CloudStore(MemoryStore()).upload_dir(tmp, prefix="p")


async def _download_file_chunked(mp: pytest.MonkeyPatch, tmp: Path, seen: dict) -> None:
    mp.setattr(chunked, "_download_chunked_locked", _spy(seen))
    await chunked.download_file_chunked(
        "k", local_path=tmp / "out", store=MemoryStore()
    )


#: ``(defining qualname, driver, expected settings)`` for every public
#: function that takes one of :data:`_SETTING_PARAMS`.
_CASES: list[tuple[str, Callable[..., Awaitable[None]], dict[str, int]]] = [
    (
        "application_sdk.storage.batch.download_prefix",
        _download_prefix,
        {"max_concurrency": _TRANSFERS},
    ),
    (
        "application_sdk.storage.batch.upload_prefix",
        _upload_prefix,
        {"max_concurrency": _TRANSFERS},
    ),
    (
        "application_sdk.storage.transfer.upload",
        _transfer_upload,
        {"max_concurrency": _TRANSFERS},
    ),
    (
        "application_sdk.storage.cloud.CloudStore.download",
        _cloud_download,
        {"max_concurrency": _TRANSFERS},
    ),
    (
        "application_sdk.storage.cloud.CloudStore.upload_dir",
        _cloud_upload_dir,
        {"max_concurrency": _TRANSFERS},
    ),
    (
        "application_sdk.storage.chunked.download_file_chunked",
        _download_file_chunked,
        {
            "chunk_size_bytes": _CHUNK_SIZE,
            "max_concurrent_chunks": _CHUNK_CONCURRENCY,
        },
    ),
]


@pytest.mark.parametrize(
    ("name", "drive", "expected"), _CASES, ids=[c[0].rsplit(".", 2)[-1] for c in _CASES]
)
async def test_unset_parameter_takes_the_deployment_setting(
    name: str,
    drive: Callable[..., Awaitable[None]],
    expected: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    seen: dict[str, Any] = {}
    with pytest.raises(_Captured):
        await drive(monkeypatch, tmp_path, seen)
    assert seen == expected, name


def _public_setting_takers() -> set[str]:
    """Qualified names of public storage functions and methods with a
    parameter in :data:`_SETTING_PARAMS`, by the module that defines them."""
    found: set[str] = set()
    for info in pkgutil.walk_packages(storage_pkg.__path__, "application_sdk.storage."):
        if any(part.startswith("_") for part in info.name.split(".")):
            continue
        module = importlib.import_module(info.name)
        for attr, obj in vars(module).items():
            if attr.startswith("_") or getattr(obj, "__module__", None) != info.name:
                continue
            members = [(attr, obj)]
            if inspect.isclass(obj):
                members = [
                    (f"{attr}.{m}", f)
                    for m, f in vars(obj).items()
                    if not m.startswith("_") and inspect.isfunction(f)
                ]
            for qual, fn in members:
                if not callable(fn):
                    continue
                try:
                    params = inspect.signature(fn).parameters
                except (TypeError, ValueError):
                    continue
                if _SETTING_PARAMS & params.keys():
                    found.add(f"{info.name}.{qual}")
    return found


def test_every_public_setting_taker_is_covered() -> None:
    """A new public function that takes one of these parameters must join
    :data:`_CASES`, so its default cannot silently hard-code a value again."""
    assert _public_setting_takers() == {name for name, _, _ in _CASES}


@pytest.mark.parametrize("name", [c[0] for c in _CASES])
def test_the_parameter_defaults_to_none(name: str) -> None:
    """``None`` is what defers to the setting; a literal default would not."""
    parts = name.split(".")
    module = importlib.import_module(".".join(parts[:3]))
    fn: Any = module
    for part in parts[3:]:
        fn = getattr(fn, part)
    params = inspect.signature(fn).parameters
    defaults = {p: params[p].default for p in _SETTING_PARAMS & params.keys()}
    assert defaults and all(d is None for d in defaults.values()), defaults


@pytest.mark.parametrize(
    ("env", "reader", "default"),
    [
        (
            "ATLAN_MAX_CONCURRENT_STORAGE_TRANSFERS",
            "max_concurrent_storage_transfers",
            4,
        ),
        (
            "ATLAN_FILE_REF_CHUNK_SIZE_BYTES",
            "file_ref_chunk_size_bytes",
            16 * 1024 * 1024,
        ),
        ("ATLAN_FILE_REF_CHUNK_CONCURRENCY", "file_ref_chunk_concurrency", 4),
    ],
)
@pytest.mark.parametrize("value", ["0", "-1"])
def test_a_non_positive_setting_keeps_the_default(
    env: str, reader: str, default: int, value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``0`` would hang a chunked download on ``Semaphore(0)`` or raise in
    ``range(0, size, 0)``; the reader warns and keeps the default instead.
    ``constants`` is hidden so the reader takes its own env path, as on the
    API host; ``test_api_distribution`` pins that ``constants`` agrees."""
    import sys

    from application_sdk.storage import _settings

    monkeypatch.delitem(sys.modules, "application_sdk.constants")
    monkeypatch.setenv(env, value)
    assert getattr(_settings, reader)() == default


@pytest.mark.parametrize(
    "kwargs", [{"chunk_size_bytes": 0}, {"max_concurrent_chunks": 0}]
)
async def test_download_file_chunked_rejects_a_non_positive_argument(
    kwargs: dict[str, int], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from application_sdk.storage.errors import StorageConfigError

    seen: dict[str, Any] = {}
    monkeypatch.setattr(chunked, "_download_chunked_locked", _spy(seen))
    with pytest.raises(StorageConfigError):
        await chunked.download_file_chunked(
            "k", local_path=tmp_path / "out", store=MemoryStore(), **kwargs
        )
    assert seen == {}
