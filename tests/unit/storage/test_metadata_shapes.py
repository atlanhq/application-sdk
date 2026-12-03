"""Storage metadata comes back as named records, never bare tuples (FND-5634).

``get_file_meta`` returns a :class:`FileMeta` and ``list_keys_with_meta`` a
:class:`ListedObject` per key. Both are ``NamedTuple``s, so the field names
match :class:`DataObject` and code that still unpacks the old tuples keeps
working. ``list_data_keys_with_meta`` is deprecated in favour of
``list_data_objects``.
"""

from __future__ import annotations

import ast
import inspect

import pytest
from obstore.store import MemoryStore

import application_sdk.storage as storage
from application_sdk.storage import (
    DataObject,
    FileMeta,
    ListedObject,
    get_file_meta,
    list_data_keys_with_meta,
    list_data_objects,
    list_keys_with_meta,
    upload_bytes,
)


@pytest.fixture
def store() -> MemoryStore:
    return MemoryStore()


class TestFileMeta:
    async def test_get_file_meta_returns_named_fields(self, store) -> None:
        await upload_bytes("d/a.bin", b"12345", store=store, normalize=False)

        meta = await get_file_meta("d/a.bin", store, normalize=False)

        assert isinstance(meta, FileMeta)
        assert meta.size == 5
        assert meta.etag is None or isinstance(meta.etag, str)

    async def test_old_tuple_shape_still_unpacks(self, store) -> None:
        await upload_bytes("d/a.bin", b"12345", store=store, normalize=False)

        meta = await get_file_meta("d/a.bin", store, normalize=False)
        assert meta is not None
        size, etag = meta

        assert (size, etag) == (meta.size, meta.etag)
        assert meta[0] == 5

    async def test_miss_is_none(self, store) -> None:
        assert await get_file_meta("d/missing", store, normalize=False) is None


class TestListedObject:
    async def test_list_keys_with_meta_returns_named_fields(self, store) -> None:
        await upload_bytes("d/a.bin", b"123", store=store, normalize=False)

        objs = await list_keys_with_meta("d/", store, normalize=False)

        # upload_bytes writes a .sha256 sidecar; the raw listing keeps it.
        assert [o.key for o in objs] == ["d/a.bin", "d/a.bin.sha256"]
        assert all(isinstance(o, ListedObject) for o in objs)
        assert objs[0].size == 3

    async def test_old_tuple_shape_still_unpacks(self, store) -> None:
        await upload_bytes("d/a.bin", b"123", store=store, normalize=False)

        objs = await list_keys_with_meta("d/", store, normalize=False)

        assert [(k, s, e) for k, s, e in objs] == [
            (o.key, o.size, o.etag) for o in objs
        ]

    def test_field_names_match_data_object(self) -> None:
        data_fields = list(DataObject.__dataclass_fields__)
        assert list(ListedObject._fields) == data_fields[: len(ListedObject._fields)]
        assert list(FileMeta._fields) == ["size", "etag"]


class TestListDataKeysWithMetaDeprecated:
    async def test_warns_and_agrees_with_list_data_objects(self, store) -> None:
        await upload_bytes("d/a.bin", b"123", store=store, normalize=False)

        objects = await list_data_objects("d/", store, normalize=False)
        with pytest.warns(DeprecationWarning, match="list_data_objects"):
            listed = await list_data_keys_with_meta("d/", store, normalize=False)

        assert listed == [(o.key, o.size, o.etag) for o in objects]
        assert all(isinstance(o, ListedObject) for o in listed)


def _bare_int_tuples(annotation: str) -> list[str]:
    """``tuple[...]`` subscripts in *annotation* that carry an ``int`` element.

    A size is the ``int`` in every storage metadata tuple; a public return
    annotation holding one is the shape this module replaced with
    :class:`FileMeta` / :class:`ListedObject`.
    """
    found = []
    for node in ast.walk(ast.parse(annotation, mode="eval")):
        if (
            isinstance(node, ast.Subscript)
            and isinstance(node.value, ast.Name)
            and node.value.id == "tuple"
            and any(
                isinstance(n, ast.Name) and n.id == "int" for n in ast.walk(node.slice)
            )
        ):
            found.append(ast.unparse(node))
    return found


def _public_functions():
    for name in storage.__all__:
        obj = getattr(storage, name)
        if inspect.isclass(obj):
            for attr, member in vars(obj).items():
                if not attr.startswith("_") and inspect.isfunction(member):
                    yield f"{name}.{attr}", member
        elif callable(obj):
            yield name, inspect.unwrap(obj)


class TestNoBareMetadataTuples:
    def test_guard_flags_the_old_shapes(self) -> None:
        assert _bare_int_tuples("tuple[int, str | None] | None")
        assert _bare_int_tuples("list[tuple[str, int, str | None]]")
        assert not _bare_int_tuples("tuple[ObjectStore, dict[str, str] | None]")
        assert not _bare_int_tuples("list[ListedObject]")

    def test_no_public_storage_function_returns_one(self) -> None:
        offenders = {}
        for name, fn in _public_functions():
            annotation = getattr(fn, "__annotations__", {}).get("return")
            if isinstance(annotation, str):
                bad = _bare_int_tuples(annotation)
                if bad:
                    offenders[name] = bad
        assert offenders == {}, (
            "Return a NamedTuple (FileMeta, ListedObject) or DataObject, "
            f"not a bare metadata tuple: {offenders}"
        )
