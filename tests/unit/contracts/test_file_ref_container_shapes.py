"""Every container shape a contract may declare a ``FileReference`` in is walked.

Payload safety (``validate_payload_safety``) admits a ref inside a set,
frozenset, deque, ``Sequence``, ``Mapping``, fixed tuple or dataclass, not only
a model, list, tuple or dict. Each of those refs is a hand-off like any other,
so persist must make it durable, materialise must download it, the boundary
must demote its ``store=UPSTREAM`` tag, and cleanup must find it. Before
FND-6194 the walkers descended only models, lists, tuples and dicts: a ref in
any other shape came back ephemeral, carrying the producing pod's local path,
and an upstream tag wrapped in a frozenset or dataclass slipped past the
boundary.

The matrix here is the payload check's accepted shapes; a shape added to
``_collection_kind`` without a row here is a shape the walk may miss.
"""

from __future__ import annotations

import os
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, is_dataclass
from pathlib import Path
from typing import Annotated
from unittest import mock

import pytest
from pydantic import BaseModel, ConfigDict

from application_sdk.contracts.base import Input, Output
from application_sdk.contracts.types import FileReference, MaxItems, StoreTarget
from application_sdk.execution._temporal.app_workflow import _validate_workflow_input
from application_sdk.storage.factory import create_memory_store
from application_sdk.storage.file_ref_sync import (
    _find_file_refs,
    has_refs_to_materialize,
    has_refs_to_persist,
    materialize_file_refs,
    persist_file_refs,
)


@dataclass(frozen=True)
class _RefBox:
    ref: FileReference


class _RefModel(BaseModel):
    ref: FileReference


class _Shapes(BaseModel):
    """One field per container shape the payload check accepts around a ref."""

    plain: FileReference
    in_list: Annotated[list[FileReference], MaxItems(2)]
    in_tuple: Annotated[tuple[FileReference, ...], MaxItems(2)]
    in_fixed_tuple: tuple[FileReference, int]
    in_set: Annotated[set[FileReference], MaxItems(2)]
    in_frozenset: Annotated[frozenset[FileReference], MaxItems(2)]
    in_deque: Annotated[deque[FileReference], MaxItems(2)]
    in_sequence: Annotated[Sequence[FileReference], MaxItems(2)]
    in_dict: Annotated[dict[str, FileReference], MaxItems(2)]
    in_mapping: Annotated[Mapping[str, FileReference], MaxItems(2)]
    in_dataclass: _RefBox
    in_model: _RefModel
    in_union: FileReference | int
    in_dataclass_list: Annotated[list[_RefBox], MaxItems(2)]


#: Field name → the refs it holds, read back from a (possibly rebuilt) model.
_READ: dict[str, object] = {
    "plain": lambda v: [v],
    "in_list": list,
    "in_tuple": list,
    "in_fixed_tuple": lambda v: [v[0]],
    "in_set": list,
    "in_frozenset": list,
    "in_deque": list,
    "in_sequence": list,
    "in_dict": lambda v: list(v.values()),
    "in_mapping": lambda v: list(v.values()),
    "in_dataclass": lambda v: [v.ref],
    "in_model": lambda v: [v.ref],
    "in_union": lambda v: [v],
    "in_dataclass_list": lambda v: [box.ref for box in v],
}
SHAPES = sorted(_READ)


def _refs_in(model: BaseModel, name: str) -> list[FileReference]:
    refs = _READ[name](getattr(model, name))  # type: ignore[operator]
    assert refs and all(isinstance(r, FileReference) for r in refs)
    return refs


def _build(contract: type[BaseModel], make) -> BaseModel:
    """A *contract* instance with a distinct ``make(tag)`` ref in every shape."""
    return contract(
        plain=make("plain"),
        in_list=[make("in_list")],
        in_tuple=(make("in_tuple"),),
        in_fixed_tuple=(make("in_fixed_tuple"), 1),
        in_set={make("in_set")},
        in_frozenset=frozenset({make("in_frozenset")}),
        in_deque=deque([make("in_deque")]),
        in_sequence=[make("in_sequence")],
        in_dict={"k": make("in_dict")},
        in_mapping={"k": make("in_mapping")},
        in_dataclass=_RefBox(ref=make("in_dataclass")),
        in_model=_RefModel(ref=make("in_model")),
        in_union=make("in_union"),
        in_dataclass_list=[_RefBox(ref=make("in_dataclass_list"))],
    )


class _ShapesOutput(Output, _Shapes):
    pass


class _ShapesInput(Input, _Shapes):
    model_config = ConfigDict(extra="allow")


def test_every_shape_is_a_contract_the_payload_check_accepts() -> None:
    """Class definition above did not raise: each shape is a legal contract."""
    assert set(_ShapesOutput.model_fields) >= set(SHAPES)


def test_the_walk_finds_a_ref_in_every_shape(tmp_path: Path) -> None:
    out = _build(
        _ShapesOutput, lambda tag: FileReference(local_path=str(tmp_path / tag))
    )

    found = {Path(r.local_path).name for r in _find_file_refs(out)}

    assert found == set(SHAPES)


async def test_persist_makes_the_ref_in_every_shape_durable(tmp_path: Path) -> None:
    def make(tag: str) -> FileReference:
        path = tmp_path / tag
        path.write_bytes(tag.encode())
        return FileReference(local_path=str(path))

    out = _build(_ShapesOutput, make)
    assert has_refs_to_persist(out)

    persisted = await persist_file_refs(create_memory_store(), out)

    assert isinstance(persisted, _ShapesOutput)
    not_durable = [
        name
        for name in SHAPES
        for ref in _refs_in(persisted, name)
        if not ref.is_durable or ref.storage_path is None
    ]
    assert not_durable == []
    assert not has_refs_to_persist(persisted)


async def test_persist_keeps_each_container_type(tmp_path: Path) -> None:
    def make(tag: str) -> FileReference:
        path = tmp_path / tag
        path.write_bytes(tag.encode())
        return FileReference(local_path=str(path))

    persisted = await persist_file_refs(
        create_memory_store(), _build(_ShapesOutput, make)
    )

    assert type(persisted.in_set) is set
    assert type(persisted.in_frozenset) is frozenset
    assert type(persisted.in_deque) is deque
    assert type(persisted.in_tuple) is tuple
    assert is_dataclass(persisted.in_dataclass)
    assert isinstance(persisted.in_dataclass, _RefBox)


async def test_materialize_downloads_the_ref_in_every_shape(tmp_path: Path) -> None:
    store = create_memory_store()

    def make(tag: str) -> FileReference:
        path = tmp_path / "src" / tag
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(tag.encode())
        return FileReference(local_path=str(path))

    persisted = await persist_file_refs(store, _build(_ShapesOutput, make))
    by_tag = {
        name: ref.model_copy(update={"local_path": None})
        for name in SHAPES
        for ref in _refs_in(persisted, name)
    }
    remote = _build(_ShapesInput, lambda tag: by_tag[tag])
    assert has_refs_to_materialize(remote)

    local = await materialize_file_refs(store, remote)

    for name in SHAPES:
        for ref in _refs_in(local, name):
            assert ref.local_path is not None, name
            assert open(ref.local_path, "rb").read() == name.encode()
            os.unlink(ref.local_path)


class TestBoundaryDemotesUpstreamRefsInEveryShape:
    @pytest.fixture(autouse=True)
    def _no_workflow_logger(self):
        with mock.patch(
            "application_sdk.execution._temporal.app_workflow._safe_log"
        ) as log:
            self.log = log
            yield

    @staticmethod
    def _upstream(tag: str) -> FileReference:
        return FileReference(
            storage_path=f"artifacts/{tag}/x.json",
            is_durable=True,
            store=StoreTarget.UPSTREAM,
        )

    def _assert_all_demoted(self, out: BaseModel) -> None:
        still_upstream = [
            name
            for name in SHAPES
            for ref in _refs_in(out, name)
            if ref.store is not StoreTarget.DEPLOYMENT
        ]
        assert still_upstream == []

    def test_typed_input(self) -> None:
        typed = _build(_ShapesInput, self._upstream)

        out = _validate_workflow_input(typed, _ShapesInput)

        self._assert_all_demoted(out)
        assert self.log.call_count == len(SHAPES)

    def test_wire_payload_after_a_json_round_trip(self) -> None:
        """The decoded shapes are real refs and dataclasses, not dicts."""
        raw = _build(_ShapesInput, self._upstream).model_dump(mode="json")

        out = _validate_workflow_input(raw, _ShapesInput)

        assert isinstance(out.in_dataclass, _RefBox)
        assert isinstance(out.in_frozenset, frozenset)
        self._assert_all_demoted(out)

    def test_a_typed_ref_in_model_extras(self) -> None:
        # A typed ref an app put in extras in-process (continue_with) stays a ref.
        typed = _build(_ShapesInput, self._upstream).model_copy(
            update={"state": frozenset({self._upstream("extra")})}
        )
        assert "state" in (typed.model_extra or {})

        out = _validate_workflow_input(typed, _ShapesInput)

        (ref,) = (out.model_extra or {})["state"]
        assert ref.store is StoreTarget.DEPLOYMENT
        self._assert_all_demoted(out)
