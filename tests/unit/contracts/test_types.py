"""Unit tests for application_sdk.contracts.types."""

import json
from collections import deque
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Annotated

import pytest
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from application_sdk.contracts.base import Input
from application_sdk.contracts.types import (
    AssetArtifact,
    BoundedList,
    ConnectionAttributes,
    FileReference,
    MaxItems,
    StorageTier,
    TreeSelection,
    asset_artifact_fields,
    asset_artifact_marker,
)

# =============================================================================
# MaxItems
# =============================================================================


class TestMaxItems:
    def test_is_frozen_dataclass(self) -> None:
        mi = MaxItems(limit=100)
        assert mi.limit == 100
        with pytest.raises((AttributeError, TypeError)):
            mi.limit = 200  # type: ignore[misc]

    def test_equality(self) -> None:
        assert MaxItems(100) == MaxItems(100)
        assert MaxItems(100) != MaxItems(200)

    def test_hash(self) -> None:
        # Frozen dataclasses should be hashable
        s = {MaxItems(100), MaxItems(200), MaxItems(100)}
        assert len(s) == 2

    def test_zero_limit_allowed(self) -> None:
        mi = MaxItems(limit=0)
        assert mi.limit == 0

    def test_large_limit(self) -> None:
        mi = MaxItems(limit=1_000_000)
        assert mi.limit == 1_000_000


class _BoundedInput(Input):
    ids: Annotated[list[str], MaxItems(10)] = Field(default_factory=list)


class TestMaxItemsIsEnforced:
    """``MaxItems`` was a plain dataclass pydantic ignored: a field bounded at 10
    validated 100,000 items, and the payload failed only when Temporal refused it."""

    def test_eleven_items_against_a_bound_of_ten_is_rejected(self) -> None:
        assert len(_BoundedInput(ids=["a"] * 10).ids) == 10
        with pytest.raises(ValidationError, match="at most 10 items"):
            _BoundedInput(ids=["a"] * 11)

    def test_oversized_payload_fails_at_construction(self) -> None:
        # The probe that measured a 2.3 MB payload with no SDK error.
        with pytest.raises(ValidationError):
            _BoundedInput(ids=["x" * 20] * 100_000)

    def test_decoding_an_oversized_payload_is_rejected(self) -> None:
        payload = json.dumps({"ids": ["a"] * 11})
        with pytest.raises(ValidationError, match="too_long"):
            _BoundedInput.model_validate_json(payload)

    @pytest.mark.parametrize(
        ("collection", "make"),
        [
            (list[int], list),
            (set[int], set),
            (frozenset[int], frozenset),
            (tuple[int, ...], tuple),
            (deque[int], deque),
            (Sequence[int], list),
            (dict[str, int], lambda r: {str(i): i for i in r}),
            (Mapping[str, int], lambda r: {str(i): i for i in r}),
            (list[int] | None, list),
            (list, list),
            (dict, lambda r: {i: i for i in r}),
        ],
    )
    def test_every_collection_kind_is_bounded(self, collection, make) -> None:
        adapter = TypeAdapter(Annotated[collection, MaxItems(3)])
        adapter.validate_python(make(range(3)))
        with pytest.raises(ValidationError):
            adapter.validate_python(make(range(4)))

    def test_optional_collection_still_accepts_none(self) -> None:
        adapter = TypeAdapter(Annotated[list[int] | None, MaxItems(3)])
        assert adapter.validate_python(None) is None

    def test_collection_member_of_a_mixed_union_is_bounded(self) -> None:
        adapter = TypeAdapter(Annotated[list[int] | int, MaxItems(3)])
        assert adapter.validate_python(1_000_000) == 1_000_000
        with pytest.raises(ValidationError):
            adapter.validate_python([1, 2, 3, 4])

    @pytest.mark.parametrize(
        ("field_type", "value"),
        [
            (int, 123456),
            (str, "longer than three"),
            (FileReference | None, None),
            (tuple[int, int, int, int], (1, 2, 3, 4)),
        ],
    )
    def test_non_collection_stays_inert(self, field_type, value) -> None:
        """On anything but a collection ``MaxItems`` was always a no-op. It stays
        one: pydantic would read ``max_length`` on a ``str`` as a character limit
        and refuse it on an ``int`` at every validation."""
        adapter = TypeAdapter(Annotated[field_type, MaxItems(3)])
        assert adapter.validate_python(value) == value

    def test_bare_class_marker_applies_no_bound(self) -> None:
        """``BoundedList`` puts the class, not an instance, in ``Annotated``."""

        class Holder(BaseModel):
            items: BoundedList[str]

        assert len(Holder(items=["a"] * 50).items) == 50

    def test_json_schema_carries_the_bound(self) -> None:
        assert (
            TypeAdapter(Annotated[list[str], MaxItems(3)]).json_schema()["maxItems"]
            == 3
        )
        assert (
            TypeAdapter(Annotated[dict[str, str], MaxItems(3)]).json_schema()[
                "maxProperties"
            ]
            == 3
        )

    def test_connection_admin_lists_are_bounded(self) -> None:
        ConnectionAttributes(admin_users=["u"] * 10_000)
        with pytest.raises(ValidationError):
            ConnectionAttributes(admin_users=["u"] * 10_001)


# =============================================================================
# FileReference
# =============================================================================


class TestFileReference:
    def test_default_field_values(self) -> None:
        ref = FileReference()
        assert ref.local_path is None
        assert ref.storage_path is None
        assert ref.is_durable is False
        assert ref.file_count == 1

    def test_is_frozen(self) -> None:
        ref = FileReference(local_path="/tmp/file.txt")
        with pytest.raises((ValidationError, AttributeError, TypeError)):
            ref.local_path = "/other/path"  # type: ignore[misc]

    def test_explicit_construction(self) -> None:
        ref = FileReference(
            local_path="/data/output.jsonl",
            storage_path="artifacts/output.jsonl",
            is_durable=True,
            file_count=5,
        )
        assert ref.local_path == "/data/output.jsonl"
        assert ref.storage_path == "artifacts/output.jsonl"
        assert ref.is_durable is True
        assert ref.file_count == 5

    def test_from_local_nonexistent_path(self) -> None:
        ref = FileReference.from_local("/nonexistent/file.json")
        assert ref.local_path == str(Path("/nonexistent/file.json"))
        assert ref.is_durable is False

    def test_from_local_with_path_object(self, tmp_path: Path) -> None:
        f = tmp_path / "data.csv"
        f.write_text("col1,col2\n1,2\n")
        ref = FileReference.from_local(f)
        assert ref.local_path == str(f)
        assert ref.file_count == 1
        assert ref.is_durable is False

    def test_from_local_string_path(self, tmp_path: Path) -> None:
        f = tmp_path / "results.parquet"
        f.write_bytes(b"PAR1fake")
        ref = FileReference.from_local(str(f))
        assert ref.local_path == str(f)
        assert ref.file_count == 1
        assert ref.is_durable is False

    def test_equality(self) -> None:
        ref1 = FileReference(local_path="/tmp/a.json", file_count=1)
        ref2 = FileReference(local_path="/tmp/a.json", file_count=1)
        ref3 = FileReference(local_path="/tmp/b.json", file_count=1)
        assert ref1 == ref2
        assert ref1 != ref3

    def test_hashable(self) -> None:
        ref1 = FileReference(local_path="/tmp/a.json")
        ref2 = FileReference(local_path="/tmp/b.json")
        s = {ref1, ref2}
        assert len(s) == 2

    def test_file_count_default_is_one(self) -> None:
        ref = FileReference()
        assert ref.file_count == 1

    def test_file_count_directory_ref(self) -> None:
        ref = FileReference(
            local_path="/tmp/output",
            storage_path="artifacts/output/",
            is_durable=True,
            file_count=42,
        )
        assert ref.file_count == 42

    # ---- auto_materialize escape hatch (BLDX-1155) ---------------------

    def test_auto_materialize_defaults_to_true(self) -> None:
        ref = FileReference()
        assert ref.auto_materialize is True

    def test_auto_materialize_can_be_disabled(self) -> None:
        ref = FileReference(local_path="/tmp/x", auto_materialize=False)
        assert ref.auto_materialize is False

    def test_auto_materialize_round_trips_through_model_dump(self) -> None:
        ref = FileReference(local_path="/tmp/x", auto_materialize=False)
        dumped = ref.model_dump()
        restored = FileReference.model_validate(dumped)
        assert restored.auto_materialize is False

    # ---- from_local() directory file_count fix (BLDX-1155) ------------

    def test_from_local_single_file_counts_one(self, tmp_path: Path) -> None:
        f = tmp_path / "single.txt"
        f.write_text("hi")
        ref = FileReference.from_local(f)
        assert ref.file_count == 1

    def test_from_local_directory_counts_all_files(self, tmp_path: Path) -> None:
        d = tmp_path / "tree"
        d.mkdir()
        (d / "a.txt").write_text("a")
        (d / "b.txt").write_text("b")
        sub = d / "sub"
        sub.mkdir()
        (sub / "c.txt").write_text("c")
        ref = FileReference.from_local(d)
        assert ref.file_count == 3

    def test_from_local_skips_local_sha256_markers(self, tmp_path: Path) -> None:
        """FND-3406: persist and verify skip ``.sha256`` markers, so the count must."""
        d = tmp_path / "tree"
        (d / "sub").mkdir(parents=True)
        (d / "a.json").write_text("a")
        (d / "a.json.sha256").write_text("0" * 64)
        (d / "sub" / "b.json").write_text("b")
        (d / "sub" / "b.json.sha256").write_text("0" * 64)
        ref = FileReference.from_local(d)
        assert ref.file_count == 2

    async def test_from_local_after_download_matches_the_download(
        self, tmp_path: Path
    ) -> None:
        """The reported path: a directory ref built from a download's output."""
        from application_sdk.storage.factory import create_memory_store
        from application_sdk.storage.ops import _put
        from application_sdk.storage.transfer import download

        store = create_memory_store()
        for name in ("0.json", "1.json"):
            await _put(f"artifacts/x/{name}", b"{}\n", store)
        dl = await download("artifacts/x/", str(tmp_path / "out"), store=store)

        ref = FileReference.from_local(tmp_path / "out")

        assert any(p.name.endswith(".sha256") for p in (tmp_path / "out").iterdir())
        assert ref.file_count == dl.ref.file_count == 2

    def test_from_local_empty_directory_counts_zero(self, tmp_path: Path) -> None:
        d = tmp_path / "empty"
        d.mkdir()
        ref = FileReference.from_local(d)
        assert ref.file_count == 0

    def test_from_local_nonexistent_keeps_default_count(self) -> None:
        # Does not stat the path eagerly for non-existent inputs.
        ref = FileReference.from_local("/does/not/exist")
        assert ref.file_count == 1

    def test_from_local_oserror_falls_back_to_one(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """OSError from safe_list_directory uses file_count=1 fallback."""
        import application_sdk.contracts.types as types_module

        monkeypatch.setattr(
            types_module,
            "safe_list_directory",
            lambda _: (_ for _ in ()).throw(OSError("sandbox")),
        )
        ref = FileReference.from_local(tmp_path)
        assert ref.file_count == 1

    # ---- rglob listing race ---------------------------------------------

    def test_from_local_finds_files_when_rglob_returns_empty(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """Mock ``Path.rglob`` to return empty (cpython#146646 silent-
        swallow); ``file_count`` must still reflect the real tree."""
        d = tmp_path / "tree"
        d.mkdir()
        (d / "a.txt").write_text("a")
        (d / "b.txt").write_text("b")
        sub = d / "sub"
        sub.mkdir()
        (sub / "c.txt").write_text("c")

        # Inject the listing transient.
        # Regression guard: a future revert to Path.rglob would re-trigger this mock.
        monkeypatch.setattr(Path, "rglob", lambda self, pat: iter([]))

        ref = FileReference.from_local(d)

        # On main: file_count == 0 (the bug). After fix: 3.
        assert ref.file_count == 3


# =============================================================================
# UploadInput / DownloadInput — ref field symmetry
# =============================================================================


class TestUploadDownloadRefSymmetry:
    """UploadInput.ref must be symmetric with DownloadInput.ref (both optional)."""

    def test_upload_input_ref_defaults_to_none(self) -> None:
        from application_sdk.contracts.storage import UploadInput

        assert UploadInput().ref is None

    def test_upload_input_ref_accepts_file_reference(self) -> None:
        from application_sdk.contracts.storage import UploadInput

        ref = FileReference(local_path="/tmp/x.jsonl", storage_path="artifacts/x.jsonl")
        assert UploadInput(ref=ref).ref == ref

    def test_download_input_ref_defaults_to_none(self) -> None:
        from application_sdk.contracts.storage import DownloadInput

        assert DownloadInput().ref is None

    def test_upload_and_download_ref_fields_are_symmetric(self) -> None:
        from application_sdk.contracts.storage import DownloadInput, UploadInput

        ref = FileReference(local_path="/tmp/x.jsonl", storage_path="artifacts/x.jsonl")
        assert UploadInput(ref=ref).ref == DownloadInput(ref=ref).ref


# =============================================================================
# StorageTier
# =============================================================================


class TestStorageTier:
    def test_string_values_are_lowercase(self) -> None:
        assert StorageTier.TRANSIENT.value == "transient"
        assert StorageTier.RETAINED.value == "retained"
        assert StorageTier.PERSISTENT.value == "persistent"

    def test_reconstruct_from_value(self) -> None:
        assert StorageTier("transient") is StorageTier.TRANSIENT
        assert StorageTier("retained") is StorageTier.RETAINED
        assert StorageTier("persistent") is StorageTier.PERSISTENT


# =============================================================================
# AssetArtifact — the one reader both enforcement points share (FND-1863)
# =============================================================================


class _Marked(BaseModel):
    transformed: Annotated[FileReference | None, AssetArtifact()] = None
    bounded_and_marked: Annotated[
        list[FileReference], MaxItems(10), AssetArtifact()
    ] = []
    plain: FileReference | None = None
    count: int = 0


class _Inherited(_Marked):
    extra: int = 0


class _NotAModel:
    transformed = None


class TestAssetArtifactMarker:
    """The marker, and the single reader the guard and the interceptor share.

    Two callers act on this answer and they have to act on the *same* one: a
    field the guard exempts from hand-declaration but the interceptor does not
    model-validate would be a boundary nothing checks at all.  These tests are
    on the reader for that reason — there is deliberately only one.
    """

    def test_reads_the_marker_off_the_annotation(self) -> None:
        assert isinstance(asset_artifact_marker(_Marked, "transformed"), AssetArtifact)

    def test_coexists_with_other_annotated_metadata(self) -> None:
        """``MaxItems`` and the marker sit side by side, as they do on the SDK's own field."""
        assert asset_artifact_marker(_Marked, "bounded_and_marked") is not None

    def test_an_unmarked_field_reads_as_none(self) -> None:
        assert asset_artifact_marker(_Marked, "plain") is None
        assert asset_artifact_marker(_Marked, "count") is None

    def test_an_unknown_field_reads_as_none(self) -> None:
        assert asset_artifact_marker(_Marked, "nope") is None

    def test_no_owner_reads_as_none(self) -> None:
        """A bare reference has no annotation, so it can carry no marker."""
        assert asset_artifact_marker(None, "transformed") is None

    def test_a_non_pydantic_class_reads_as_none(self) -> None:
        assert asset_artifact_marker(_NotAModel, "transformed") is None

    def test_a_subclass_inherits_the_marker(self) -> None:
        """``model_fields`` resolves the MRO — this is what exempts the fleet.

        Every SQL connector's output contract subclasses the SDK's, and none of
        them marks anything of its own.
        """
        assert asset_artifact_marker(_Inherited, "transformed") is not None

    def test_the_field_set_is_every_marked_field(self) -> None:
        assert asset_artifact_fields(_Marked) == frozenset(
            {"transformed", "bounded_and_marked"}
        )
        assert asset_artifact_fields(_Inherited) == frozenset(
            {"transformed", "bounded_and_marked"}
        )
        assert asset_artifact_fields(_NotAModel) == frozenset()

    def test_the_model_is_the_atlas_asset_backbone(self) -> None:
        """The marker names its own model, so nothing else has to hardcode it."""
        from pyatlan_v9.model.assets import Asset

        assert AssetArtifact.model() is Asset

    def test_the_sdks_own_transformed_files_field_is_marked(self) -> None:
        """The fleet-wide fact this exists for, asserted on the real contract.

        ``ExtractionOutput.transformed_files`` is declared by the SDK, populated
        by ``SqlApp.run()`` and written by ``SqlApp.transform_entity``.  If this
        marker were ever dropped, every SQL connector would be back to
        hand-authoring an envelope for it — an error at v4.0.
        """
        from application_sdk.templates.contracts.sql_metadata import ExtractionOutput

        assert "transformed_files" in asset_artifact_fields(ExtractionOutput)


class _RedeclaredPlain(_Marked):
    """Redeclares the marked field with no marker of its own.

    The shape a connector reaches for when it wants a narrower type or its own
    ``Field(...)``. Pydantic rebuilds the metadata tuple from the new annotation,
    so this subclass's own ``model_fields`` entry carries no ``AssetArtifact``.
    """

    transformed: FileReference | None = None


class _RedeclaredWithField(_Marked):
    transformed: Annotated[FileReference | None, MaxItems(1)] = None


class _RedeclaredKeepingMarker(_Marked):
    transformed: Annotated[FileReference | None, AssetArtifact()] = None


class TestMarkerSurvivesRedeclaration:
    """A subclass may narrow a marked field; it may not silently undeclare it.

    This is the path the fleet-wide claim rests on. A connector is told it can
    delete its hand-written envelope because it inherits the marker — so if
    redeclaring the field dropped the marker, that connector would land on
    ``not_declared`` on a public boundary, and at v4.0 on a hard error, having
    done exactly what it was told.
    """

    def test_pydantic_really_does_drop_the_metadata(self) -> None:
        """The premise, pinned: this is a fact about Pydantic, not a guess.

        If a future Pydantic starts carrying an inherited field's metadata
        through a redeclaration, the MRO walk becomes redundant rather than
        wrong — but the reason it exists should fail visibly instead of quietly
        becoming folklore.
        """
        own = _RedeclaredPlain.model_fields["transformed"].metadata
        assert not any(isinstance(m, AssetArtifact) for m in own)

    def test_a_bare_redeclaration_keeps_the_marker(self) -> None:
        assert asset_artifact_marker(_RedeclaredPlain, "transformed") is not None

    def test_a_redeclaration_with_other_metadata_keeps_the_marker(self) -> None:
        assert asset_artifact_marker(_RedeclaredWithField, "transformed") is not None

    def test_a_redeclaration_restating_the_marker_keeps_it(self) -> None:
        assert (
            asset_artifact_marker(_RedeclaredKeepingMarker, "transformed") is not None
        )

    def test_the_field_set_covers_a_redeclared_field(self) -> None:
        assert "transformed" in asset_artifact_fields(_RedeclaredPlain)

    def test_redeclaring_an_unmarked_field_stays_unmarked(self) -> None:
        """Stickiness is not contagious: only a marked ancestor confers it."""

        class _RedeclaredPlainNeighbour(_Marked):
            plain: FileReference | None = None

        assert asset_artifact_marker(_RedeclaredPlainNeighbour, "plain") is None


# =============================================================================
# TreeSelection
# =============================================================================


class _TreeModel(BaseModel):
    selection: TreeSelection = Field(default_factory=dict)


class TestTreeSelection:
    # The widget's nested shape, arbitrarily deep; {} = a node with nothing
    # chosen beneath it.
    WIRE = {"SAP": {"MM": {"MM-SRV": {"MM-SRV-PO": {}}}, "FI": {}}}

    def test_value_is_the_plain_nested_dict(self) -> None:
        value = _TreeModel(selection=self.WIRE).selection
        assert type(value) is dict
        assert value == self.WIRE

    def test_dump_round_trips_unchanged(self) -> None:
        model = _TreeModel(selection=self.WIRE)
        assert model.model_dump(mode="json")["selection"] == self.WIRE
        restored = _TreeModel.model_validate_json(model.model_dump_json())
        assert restored.selection == self.WIRE

    def test_defaults_to_empty(self) -> None:
        assert _TreeModel().selection == {}

    @pytest.mark.parametrize(
        "bad",
        [{"SAP": True}, {"SAP": {"MM": "x"}}, {"SAP": ["MM"]}, ["SAP"]],
    )
    def test_non_tree_values_are_rejected(self, bad: object) -> None:
        with pytest.raises(ValidationError):
            _TreeModel(selection=bad)

    def test_each_level_is_bounded_at_1000_children(self) -> None:
        _TreeModel(selection={"root": {str(i): {} for i in range(1000)}})
        with pytest.raises(ValidationError):
            _TreeModel(selection={"root": {str(i): {} for i in range(1001)}})
