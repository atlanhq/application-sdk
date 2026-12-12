"""Tests for the one duplicate-name rule shared by @task and @entrypoint scans.

``_collect_tasks`` and ``_scan_entrypoints`` are thin wrappers over
``_scan_named``. The parametrized tests run the same scenarios through both
wrappers on plain classes (no App registration), so the two kinds cannot
drift apart on what counts as a collision.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import pytest

from application_sdk.app._ep_registration import (
    _collect_tasks,
    _scan_entrypoints,
    _scan_named,
)
from application_sdk.app.entrypoint import EntryPointDeclarationError, entrypoint
from application_sdk.app.task import TaskDeclarationError, task
from application_sdk.contracts.base import Input, Output


class _ScanInput(Input):
    pass


class _ScanOutput(Output):
    pass


@dataclass(frozen=True)
class _Kind:
    """One declaration kind: its decorator, its scan, and its error."""

    label: str
    decorator: Callable[..., Callable[..., object]]
    scan: Callable[[type], list[str]]
    error: type[Exception]


def _task_names(cls: type) -> list[str]:
    return [meta.name for meta in _collect_tasks(cls)]


def _entrypoint_names(cls: type) -> list[str]:
    return list(_scan_entrypoints(cls))


_KINDS = [
    _Kind("task", task, _task_names, TaskDeclarationError),
    _Kind("entrypoint", entrypoint, _entrypoint_names, EntryPointDeclarationError),
]


@pytest.fixture(params=_KINDS, ids=lambda kind: kind.label)
def kind(request: pytest.FixtureRequest) -> _Kind:
    return request.param


class TestSharedDuplicateNameRule:
    def test_two_functions_with_one_name_collide(self, kind: _Kind) -> None:
        class Dup:
            @kind.decorator(name="x")
            async def first(self, input: _ScanInput) -> _ScanOutput:
                return _ScanOutput()

            @kind.decorator(name="x")
            async def second(self, input: _ScanInput) -> _ScanOutput:
                return _ScanOutput()

        with pytest.raises(kind.error) as exc_info:
            kind.scan(Dup)

        message = str(exc_info.value)
        assert "'x'" in message
        assert message.index("Dup.first") < message.index("Dup.second")

    def test_inherited_collision_names_the_defining_class(self, kind: _Kind) -> None:
        class Base:
            @kind.decorator(name="x")
            async def base_decl(self, input: _ScanInput) -> _ScanOutput:
                return _ScanOutput()

        class Child(Base):
            @kind.decorator(name="x")
            async def child_decl(self, input: _ScanInput) -> _ScanOutput:
                return _ScanOutput()

        with pytest.raises(kind.error) as exc_info:
            kind.scan(Child)

        message = str(exc_info.value)
        assert "Base.base_decl" in message
        assert "Child.child_decl" in message

    def test_override_under_the_same_attribute_stays_legal(self, kind: _Kind) -> None:
        class Base:
            @kind.decorator(name="x")
            async def decl(self, input: _ScanInput) -> _ScanOutput:
                return _ScanOutput()

        class Child(Base):
            @kind.decorator(name="x")
            async def decl(self, input: _ScanInput) -> _ScanOutput:
                return _ScanOutput()

        assert kind.scan(Child) == ["x"]

    def test_one_function_bound_to_two_attributes_stays_legal(
        self, kind: _Kind
    ) -> None:
        class Aliased:
            @kind.decorator(name="x")
            async def decl(self, input: _ScanInput) -> _ScanOutput:
                return _ScanOutput()

            decl_alias = decl

        assert kind.scan(Aliased) == ["x"]

    def test_private_attributes_are_not_scanned(self, kind: _Kind) -> None:
        class Private:
            @kind.decorator(name="x")
            async def decl(self, input: _ScanInput) -> _ScanOutput:
                return _ScanOutput()

            @kind.decorator(name="x")
            async def _hidden(self, input: _ScanInput) -> _ScanOutput:
                return _ScanOutput()

        assert kind.scan(Private) == ["x"]


class TestEntrypointOrdering:
    def test_entrypoints_are_sorted_by_name_not_attribute(self) -> None:
        class Ordered:
            @entrypoint(name="zeta")
            async def a_first(self, input: _ScanInput) -> _ScanOutput:
                return _ScanOutput()

            @entrypoint(name="alpha")
            async def b_second(self, input: _ScanInput) -> _ScanOutput:
                return _ScanOutput()

        assert _entrypoint_names(Ordered) == ["alpha", "zeta"]


@dataclass(frozen=True)
class _FakeMeta:
    name: str


class _CollisionError(Exception):
    pass


def _fake_meta(attr: object) -> _FakeMeta | None:
    return getattr(attr, "_fake_meta", None)


def _declare(name: str) -> Callable[[Callable[..., object]], Callable[..., object]]:
    def decorate(func: Callable[..., object]) -> Callable[..., object]:
        func._fake_meta = _FakeMeta(name)  # type: ignore[attr-defined]
        return func

    return decorate


class TestScanNamed:
    def test_returns_metadata_keyed_by_name_in_dir_order(self) -> None:
        class Declared:
            @_declare("b-name")
            def a_attr(self) -> None: ...

            @_declare("a-name")
            def b_attr(self) -> None: ...

            def undeclared(self) -> None: ...

        found = _scan_named(Declared, _fake_meta, lambda *_: _CollisionError())

        assert found == {"b-name": _FakeMeta("b-name"), "a-name": _FakeMeta("a-name")}

    def test_collision_receives_name_and_sorted_qualnames(self) -> None:
        calls: list[tuple[str, str, str]] = []

        def collision(name: str, first: str, second: str) -> Exception:
            calls.append((name, first, second))
            return _CollisionError()

        class Declared:
            @_declare("same")
            def zed(self) -> None: ...

            @_declare("same")
            def abc(self) -> None: ...

        with pytest.raises(_CollisionError):
            _scan_named(Declared, _fake_meta, collision)

        assert calls == [
            (
                "same",
                f"{__name__}.{Declared.__qualname__}.abc",
                f"{__name__}.{Declared.__qualname__}.zed",
            )
        ]
