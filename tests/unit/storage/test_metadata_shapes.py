"""Storage metadata is one record, :class:`ObjectMeta` (FND-5634).

``get_file_meta`` used to return ``(size, e_tag)``, ``list_keys_with_meta``
and ``list_data_keys_with_meta`` ``(key, size, e_tag)``, and
``list_data_objects`` a ``DataObject``. Now all of them return an
:class:`ObjectMeta` (``key``, ``size``, ``etag``); ``DataObject`` is one plus
``has_sidecar``.

For one release the results still read like the old tuples, with a
``DeprecationWarning``. ``TestFleetPatterns`` replays, call site by call site,
every way the consumer audit found apps reading these results, and proves
each still gives the same values and, wherever the shape is tuple-only, warns.
``TestTypeCheckers`` runs pyright over the same code, because every audited
app runs pyright in pre-commit.
"""

from __future__ import annotations

import ast
import inspect
import subprocess
import sys
import warnings
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import msgspec
import pydantic
import pytest
from obstore.store import MemoryStore
from temporalio.converter import DataConverter

import application_sdk.storage as storage
from application_sdk.storage import (
    DataObject,
    ObjectMeta,
    get_file_meta,
    list_data_keys_with_meta,
    list_data_objects,
    list_keys_with_meta,
    upload_bytes,
)
from application_sdk.storage import batch as batch_module

_UNPACK_WARNING = "Unpacking, indexing or tuple-comparing"


@pytest.fixture
def store() -> MemoryStore:
    return MemoryStore()


async def _seed(store: MemoryStore, *keys_and_bodies: tuple[str, bytes]) -> None:
    """Write each object with its ``.sha256`` sidecar, as the SDK's uploads do."""
    for key, body in keys_and_bodies:
        await upload_bytes(key, body, store=store, normalize=False)


def _assert_lister_and_unpack_warned(record: pytest.WarningsRecorder) -> None:
    """Both notices fired: the deprecated lister's, and the tuple read's."""
    messages = [str(w.message) for w in record]
    assert any("list_data_keys_with_meta is deprecated" in m for m in messages)
    assert any(m.startswith(_UNPACK_WARNING) for m in messages)


@contextmanager
def _no_deprecation_warning() -> Iterator[None]:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        yield
    deprecations = [w for w in caught if issubclass(w.category, DeprecationWarning)]
    assert deprecations == [], [str(w.message) for w in deprecations]


class TestOneRecord:
    async def test_get_file_meta_returns_object_meta_with_its_key(self, store) -> None:
        await _seed(store, ("d/a.bin", b"12345"))

        with _no_deprecation_warning():
            meta = await get_file_meta("d/a.bin", store=store, normalize=False)
            assert isinstance(meta, ObjectMeta)
            assert (meta.key, meta.size) == ("d/a.bin", 5)
            assert meta.etag is None or isinstance(meta.etag, str)

    async def test_list_keys_with_meta_returns_object_meta(self, store) -> None:
        await _seed(store, ("d/a.bin", b"123"))

        with _no_deprecation_warning():
            objs = await list_keys_with_meta("d/", store=store, normalize=False)
            assert all(isinstance(o, ObjectMeta) for o in objs)
            # The raw listing keeps the .sha256 sidecar.
            assert [(o.key, o.size) for o in objs] == [
                ("d/a.bin", 3),
                ("d/a.bin.sha256", 64),
            ]

    async def test_data_object_is_an_object_meta(self, store) -> None:
        await _seed(store, ("d/a.bin", b"123"))

        (obj,) = await list_data_objects("d/", store=store, normalize=False)

        assert isinstance(obj, ObjectMeta)
        assert (obj.key, obj.size, obj.has_sidecar) == ("d/a.bin", 3, True)

    async def test_head_and_listing_agree(self, store) -> None:
        await _seed(store, ("d/a.bin", b"123"))

        meta = await get_file_meta("d/a.bin", store=store, normalize=False)
        listed = await list_keys_with_meta("d/", store=store, normalize=False)

        assert meta is not None
        first = listed[0]
        assert (meta.key, meta.size, meta.etag) == (first.key, first.size, first.etag)

    async def test_equal_results_hash_equal(self, store) -> None:
        """Two reads of one object are equal, so they must hash equal."""
        await _seed(store, ("d/a.bin", b"123"))

        with _no_deprecation_warning():
            a = await get_file_meta("d/a.bin", store=store, normalize=False)
            b = await get_file_meta("d/a.bin", store=store, normalize=False)
            listed_a = await list_keys_with_meta("d/", store=store, normalize=False)
            listed_b = await list_keys_with_meta("d/", store=store, normalize=False)
            assert a == b
            assert hash(a) == hash(b)
            assert listed_a == listed_b
            assert {*listed_a} == {*listed_b}

    async def test_truthiness_does_not_warn(self, store) -> None:
        """``if meta:`` must not fall through to the warning ``__len__``."""
        await _seed(store, ("d/a.bin", b""))

        with _no_deprecation_warning():
            meta = await get_file_meta("d/a.bin", store=store, normalize=False)
            assert meta
            assert meta.size == 0


class TestSerialisation:
    """The record serialises as a JSON object, legacy shim included."""

    async def test_orjson_and_pydantic(self, store) -> None:
        await _seed(store, ("d/a.bin", b"123"))
        meta = await get_file_meta("d/a.bin", store=store, normalize=False)
        (obj,) = await list_data_objects("d/", store=store, normalize=False)
        assert meta is not None

        with _no_deprecation_warning():
            expected = {"key": "d/a.bin", "size": 3, "etag": meta.etag}
            assert msgspec.json.decode(msgspec.json.encode(meta)) == expected
            assert msgspec.json.decode(
                pydantic.TypeAdapter(ObjectMeta).dump_json(meta)
            ) == (expected)
            assert msgspec.json.decode(msgspec.json.encode(obj)) == {
                **expected,
                "has_sidecar": True,
            }

    async def test_temporal_payload_round_trip(self, store) -> None:
        await _seed(store, ("d/a.bin", b"123"))
        meta = await get_file_meta("d/a.bin", store=store, normalize=False)
        converter = DataConverter.default.payload_converter

        with _no_deprecation_warning():
            (payload,) = converter.to_payloads([meta])
            (back,) = converter.from_payloads([payload], [ObjectMeta])

        assert meta is not None
        assert type(back) is ObjectMeta
        assert back == ObjectMeta(meta.key, meta.size, meta.etag)


class TestFleetPatterns:
    """Each consumer-audit call site, replayed against the SDK's own results.

    The bodies mirror the apps' code (names generalised). Values must be what
    the old tuples gave; tuple-only reads must warn, naming the caller's line.
    """

    async def test_index_size_of_get_file_meta(self, store) -> None:
        """automation-engine: ``meta[0] > LIMIT`` and ``meta[0] // MiB``."""
        await _seed(store, ("d/big.txt", b"x" * 2048))
        limit = 1024

        meta = await get_file_meta("d/big.txt", store=store, normalize=False)
        assert meta is not None
        with pytest.warns(DeprecationWarning, match=_UNPACK_WARNING) as record:
            too_big = meta[0] > limit
            kib = meta[0] // 1024

        assert (too_big, kib) == (True, 2)
        assert {Path(w.filename).name for w in record} == {Path(__file__).name}

    async def test_unpack_two_in_comprehension_from_deprecated_lister(
        self, store
    ) -> None:
        """automation-engine: ``[(key[len(root)+1:], size) for key, size, _ in items]``."""
        await _seed(store, ("root/a/x.json", b"{}"), ("root/b.json", b"[1]"))
        root = "root"

        with pytest.warns(DeprecationWarning) as record:
            items = await list_data_keys_with_meta(
                f"{root}/", store=store, normalize=False
            )
            rel = [(key[len(root) + 1 :], size) for key, size, _ in items]

        assert rel == [("a/x.json", 2), ("b.json", 3)]
        _assert_lister_and_unpack_warned(record)

    async def test_list_truthiness_from_aliased_import(self, store) -> None:
        """bigquery: ``staged = await alias(prefix); if not staged: ...``."""
        list_alias = batch_module.list_keys_with_meta
        await _seed(store, ("stage/p=1/a.parquet", b"1"))

        with _no_deprecation_warning():
            staged = await list_alias("stage/p=1/", store=store, normalize=False)
            empty = await list_alias("stage/p=2/", store=store, normalize=False)

        assert staged
        assert not empty

    async def test_sum_sizes_by_unpacking(self, store) -> None:
        """databricks: ``sum(size for _, size, _ in objects)``."""
        await _seed(store, ("state/a.parquet", b"12"), ("state/b.parquet", b"345"))

        with pytest.warns(DeprecationWarning) as record:
            objects = await list_data_keys_with_meta(
                "state/", normalize=False, store=store
            )
            total = sum(size for _, size, _ in objects)

        assert total == 5
        _assert_lister_and_unpack_warned(record)

    async def test_for_loop_unpack_three_with_sidecar_skip(self, store) -> None:
        """oracle: ``for key, size, _etag in await list_keys_with_meta(prefix=base)``."""
        await _seed(
            store,
            ("batch/column/1.parquet", b"aa"),
            ("batch/.empty", b""),
            ("batch/other.txt", b"z"),
        )
        base = "batch/"
        wanted: dict[str, tuple[str, int]] = {}

        with pytest.warns(DeprecationWarning, match=_UNPACK_WARNING):
            for key, size, _etag in await list_keys_with_meta(
                prefix=base, store=store, normalize=False
            ):
                rel = key[len(base) :] if key.startswith(base) else ""
                if storage.is_sidecar_key(key):
                    continue
                if rel == ".empty" or (
                    rel.startswith("column/") and rel.endswith(".parquet")
                ):
                    wanted[rel] = (key, size)

        assert wanted == {
            ".empty": ("batch/.empty", 0),
            "column/1.parquet": ("batch/column/1.parquet", 2),
        }

    async def test_repack_filter_then_unpack_three(self, store) -> None:
        """playbook: re-pack ``(key, size, etag)`` with a filter, then loop again."""
        await _seed(
            store,
            ("cache/conn/leaf-1.sqlite", b"abc"),
            ("cache/conn/other.sqlite", b"d"),
            ("cache/conn/leaf-2.txt", b"e"),
        )
        leaf = "leaf"

        with pytest.warns(DeprecationWarning) as record:
            listed = await list_data_keys_with_meta("cache/conn/", store=store)
            objects = [
                (key, size, etag)
                for key, size, etag in listed
                if key.rpartition("/")[2].startswith(leaf) and key.endswith(".sqlite")
            ]
        stamps = [f"{size}:{etag or ''}" for _, size, etag in objects]

        assert [key for key, _, _ in objects] == ["cache/conn/leaf-1.sqlite"]
        assert stamps[0].startswith("3:")
        _assert_lister_and_unpack_warned(record)


class TestOtherTupleReads:
    """Tuple reads the audit did not find in apps, kept working all the same."""

    async def test_hash_matches_the_old_tuple_in_dicts_and_sets(self, store) -> None:
        """Equal to the old tuple, so the same hash: dict/set lookups agree."""
        await _seed(store, ("d/a.bin", b"123"))
        meta = await get_file_meta("d/a.bin", store=store, normalize=False)
        (first, _sidecar) = await list_keys_with_meta(
            "d/", store=store, normalize=False
        )
        assert meta is not None
        old_head = (meta.size, meta.etag)
        old_item = (first.key, first.size, first.etag)

        with _no_deprecation_warning():
            assert hash(meta) == hash(old_head)
            assert hash(first) == hash(old_item)
        with pytest.warns(DeprecationWarning, match=_UNPACK_WARNING):
            assert {old_head: "head"}[meta] == "head"
            assert {meta: "head"}[old_head] == "head"
            assert old_item in {first}
            assert first in {old_item}

    async def test_not_equal_to_a_plain_object_meta_until_v4(self, store) -> None:
        """The cost of the tuple hash: compare fields across result types."""
        await _seed(store, ("d/a.bin", b"123"))
        meta = await get_file_meta("d/a.bin", store=store, normalize=False)
        assert meta is not None

        assert meta != ObjectMeta(meta.key, meta.size, meta.etag)

    async def test_two_way_unpack_compare_len_slice(self, store) -> None:
        await _seed(store, ("d/a.bin", b"123"))
        meta = await get_file_meta("d/a.bin", store=store, normalize=False)
        assert meta is not None

        with pytest.warns(DeprecationWarning, match=_UNPACK_WARNING) as record:
            size, etag = meta
            assert meta == (3, meta.etag)
            assert len(meta) == 2
            assert meta[:1] == (3,)
            assert tuple(meta) == (3, etag)
            assert 3 in meta

        assert size == 3
        assert len(record) >= 6

    async def test_listed_object_compares_with_old_tuple(self, store) -> None:
        await _seed(store, ("d/a.bin", b"123"))
        (first, _sidecar) = await list_keys_with_meta(
            "d/", store=store, normalize=False
        )

        with pytest.warns(DeprecationWarning, match=_UNPACK_WARNING):
            assert first == ("d/a.bin", 3, first.etag)

    def test_isinstance_tuple_is_the_one_break(self) -> None:
        """Not a tuple subclass at runtime: the one tuple behaviour not kept."""
        from application_sdk.storage.ops import _LegacyFileMeta

        assert not isinstance(_LegacyFileMeta("k", 1, None), tuple)


_PYRIGHT_PROBE = """
from application_sdk.storage import (
    DataObject,
    ObjectMeta,
    get_file_meta,
    list_data_keys_with_meta,
    list_data_objects,
    list_keys_with_meta,
)
from application_sdk.storage.batch import list_keys_with_meta as aliased


async def probe() -> None:
    meta = await get_file_meta("k")
    if meta is None:
        return
    reveal_type(meta[0])
    too_big: bool = meta[0] > 1024
    mib: int = meta[0] // (1024 * 1024)
    size, etag = meta
    reveal_type(size)
    reveal_type(etag)
    as_record: ObjectMeta = meta
    reveal_type(meta.key)

    items = await list_data_keys_with_meta("root/", normalize=False)
    rel: list[tuple[str, int]] = [(key[5:], sz) for key, sz, _ in items]

    staged = await aliased("stage/")
    if not staged:
        return

    total: int = sum(sz for _, sz, _ in await list_data_keys_with_meta("s/"))

    for key, sz, _etag in await list_keys_with_meta(prefix="b/"):
        reveal_type(key)
        reveal_type(sz)
        reveal_type(_etag)
        tail: str = key[2:] if key.startswith("b/") else ""

    listed = await list_data_keys_with_meta("c/")
    repacked = [(k, s, e) for k, s, e in listed if k.endswith(".sqlite")]
    stamps: list[str] = [f"{s}:{e or ''}" for _, s, e in repacked]

    data: list[DataObject] = await list_data_objects("d/")
    record: ObjectMeta = data[0]
"""


class TestTypeCheckers:
    def test_fleet_patterns_type_check_under_pyright(self, tmp_path: Path) -> None:
        """Every audited app runs pyright (standard mode) in pre-commit."""
        (tmp_path / "probe.py").write_text(_PYRIGHT_PROBE, encoding="utf-8")
        (tmp_path / "pyrightconfig.json").write_text(
            msgspec.json.encode(
                {"pythonVersion": "3.11", "typeCheckingMode": "standard"}
            ).decode(),
            encoding="utf-8",
        )

        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pyright",
                "--outputjson",
                "--pythonpath",
                sys.executable,
                "--project",
                str(tmp_path),
            ],
            capture_output=True,
            text=True,
            cwd=tmp_path,
            timeout=300,
            check=False,
        )
        assert result.returncode in (0, 1), result.stderr or result.stdout[:2000]
        diagnostics = msgspec.json.decode(result.stdout)["generalDiagnostics"]

        errors = [d["message"] for d in diagnostics if d["severity"] == "error"]
        assert errors == []
        revealed = [d["message"] for d in diagnostics if d["severity"] == "information"]
        assert revealed == [
            'Type of "meta[0]" is "int"',
            'Type of "size" is "int"',
            'Type of "etag" is "str | None"',
            'Type of "meta.key" is "str"',
            'Type of "key" is "str"',
            'Type of "sz" is "int"',
            'Type of "_etag" is "str | None"',
        ]


def _bare_int_tuples(annotation: str) -> list[str]:
    """``tuple[...]`` subscripts in *annotation* that carry an ``int`` element.

    A size is the ``int`` in every storage metadata tuple; a public return
    annotation holding one is the shape :class:`ObjectMeta` replaced.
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


def _public_functions() -> Iterator[tuple[str, object]]:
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
        assert not _bare_int_tuples("list[_LegacyListedObject]")

    def test_no_public_storage_function_returns_one(self) -> None:
        offenders = {}
        for name, fn in _public_functions():
            annotation = getattr(fn, "__annotations__", {}).get("return")
            if isinstance(annotation, str):
                bad = _bare_int_tuples(annotation)
                if bad:
                    offenders[name] = bad
        assert offenders == {}, (
            f"Return ObjectMeta (or a subclass), not a bare metadata tuple: {offenders}"
        )

    def test_data_object_fields_extend_object_meta(self) -> None:
        assert list(DataObject.__dataclass_fields__) == [
            *ObjectMeta.__dataclass_fields__,
            "has_sidecar",
        ]
