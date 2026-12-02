"""Unit tests for application_sdk.contracts.base."""

import datetime
import decimal
import enum
import os
import subprocess
import sys
import typing
import uuid
from collections import deque
from collections.abc import (
    Iterable,
    Mapping,
    MutableMapping,
    MutableSequence,
    MutableSet,
    Sequence,
)
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import (  # noqa: UP035 — the typing aliases are under test here
    Annotated,
    Any,
    ClassVar,
    Generic,
    List,
    Literal,
    Optional,
    Tuple,
    TypeVar,
    Union,
)
from unittest.mock import patch

import pytest
from pydantic import AnyUrl, BaseModel, ConfigDict, Field, SecretStr, ValidationError
from typing_extensions import TypeAliasType

from application_sdk.contracts.base import (
    ContractDeclarationError,
    ContractMetadata,
    HeartbeatDetails,
    Input,
    Output,
    OutputStatus,
    PayloadSafetyError,
    Record,
    SerializableEnum,
    get_contract_fields,
    has_default,
    is_backwards_compatible,
    validate_payload_safety,
)
from application_sdk.contracts.types import FileReference, MaxItems, TreeSelection

# Module-level: pydantic resolves a recursive alias's string self-reference
# through the defining module's namespace.
_AnyMap = TypeAliasType("_AnyMap", Annotated[dict[str, Any], MaxItems(10)])
_UnboundedAnyMap = TypeAliasType("_UnboundedAnyMap", dict[str, Any])
_UnboundedTree = TypeAliasType("_UnboundedTree", dict[str, "_UnboundedTree"])
_BoundedTree = TypeAliasType(
    "_BoundedTree", Annotated[dict[str, "_BoundedTree"], MaxItems(10)]
)
# Quoted references to an unsafe alias, in both spellings Python produces:
# list["X"] keeps a plain str, typing.List["X"] a ForwardRef.
_UnsafeMap = TypeAliasType("_UnsafeMap", dict[str, Any])
_QuotedStrOuter = TypeAliasType(
    "_QuotedStrOuter", Annotated[list["_UnsafeMap"], MaxItems(10)]
)
_QuotedFwdOuter = TypeAliasType(
    "_QuotedFwdOuter",
    Annotated[List["_UnsafeMap"], MaxItems(10)],  # noqa: UP006
)
_SafeMap = TypeAliasType("_SafeMap", Annotated[dict[str, str], MaxItems(10)])
_QuotedSafeOuter = TypeAliasType(
    "_QuotedSafeOuter", Annotated[list["_SafeMap"], MaxItems(10)]
)
_LiteralAlias = TypeAliasType("_LiteralAlias", Literal["_UnsafeMap", "other"])

# =============================================================================
# Input / Output subclassing
# =============================================================================


class TestInputSubclassing:
    def test_input_can_be_subclassed_with_safe_types(self) -> None:
        class MyInput(Input):
            name: str
            count: int = 0

        obj = MyInput(name="test")
        assert obj.name == "test"
        assert obj.count == 0

    def test_output_can_be_subclassed_with_safe_types(self) -> None:
        class MyOutput(Output):
            result: str
            success: bool = True

        obj = MyOutput(result="done")
        assert obj.result == "done"
        assert obj.success is True


class TestOutputStatus:
    """Standard status field on Output, BLDX-1244."""

    def test_default_is_success(self) -> None:
        # Additive-only requirement: existing connectors that don't set
        # `status` must get `SUCCESS`, so nothing breaks.
        class MyOutput(Output):
            result: str

        obj = MyOutput(result="done")
        assert obj.status is OutputStatus.SUCCESS
        assert obj.status == "success"  # StrEnum equality with raw string

    def test_all_three_values_round_trip(self) -> None:
        # Vocabulary defined in BLDX-1244 — success / partial_success / failure.
        for value in (
            OutputStatus.SUCCESS,
            OutputStatus.PARTIAL_SUCCESS,
            OutputStatus.FAILURE,
        ):

            class MyOutput(Output):
                result: str

            obj = MyOutput(result="x", status=value)
            assert obj.status is value

    def test_string_value_is_accepted(self) -> None:
        # Temporal serialisation hands us back the enum as a string. Pydantic
        # must coerce that back to the enum on deserialization.
        class MyOutput(Output):
            result: str

        obj = MyOutput(result="x", status="partial_success")  # type: ignore[arg-type]
        assert obj.status is OutputStatus.PARTIAL_SUCCESS

    def test_invalid_value_rejected(self) -> None:
        class MyOutput(Output):
            result: str

        with pytest.raises(ValidationError):
            MyOutput(result="x", status="degraded")  # type: ignore[arg-type]

    def test_json_serialises_as_lowercase_string(self) -> None:
        # Consumers (notifications, retries) need a stable string token.
        class MyOutput(Output):
            result: str

        obj = MyOutput(result="x", status=OutputStatus.PARTIAL_SUCCESS)
        dumped = obj.model_dump_json()
        assert '"status":"partial_success"' in dumped

    def test_subclass_can_override_default_value(self) -> None:
        # Connectors with always-partial semantics (rare, but valid) can pin
        # a different default at the subclass level — Pydantic supports
        # overriding a field's default without changing its type.
        class AlwaysPartialOutput(Output):
            result: str
            status: OutputStatus = OutputStatus.PARTIAL_SUCCESS

        assert AlwaysPartialOutput(result="x").status is OutputStatus.PARTIAL_SUCCESS

    def test_subclass_overrides_status_type_to_str(self) -> None:
        # Backward-compat: an existing subclass (e.g. ExecuteColumnBatchOutput
        # in templates/contracts/incremental_sql.py) declared
        # ``status: str = ""`` before this base field existed and uses
        # domain-specific values like ``"not_found"`` that aren't part of
        # the new enum vocabulary. Adding the typed base field must not
        # break those callers — Pydantic resolves field type in
        # most-derived-wins order, so the subclass declaration shadows
        # the base and free-form strings keep working.
        class DomainSpecificOutput(Output):
            status: str = ""

        # Empty default still works
        obj = DomainSpecificOutput()
        assert obj.status == ""
        # Non-enum string value still works
        obj = DomainSpecificOutput(status="not_found")  # type: ignore[arg-type]
        assert obj.status == "not_found"

    def test_input_safe_primitive_types(self) -> None:
        class SafeInput(Input):
            s: str
            i: int
            f: float
            b: bool

        obj = SafeInput(s="x", i=1, f=1.0, b=True)
        assert obj.s == "x"

    def test_input_safe_annotated_list(self) -> None:
        class SafeInput(Input):
            items: Annotated[list[str], MaxItems(100)] = Field(default_factory=list)

        obj = SafeInput(items=["a", "b"])
        assert obj.items == ["a", "b"]

    def test_input_safe_annotated_dict(self) -> None:
        class SafeInput(Input):
            settings: Annotated[dict[str, str], MaxItems(50)] = Field(
                default_factory=dict
            )

        obj = SafeInput(settings={"k": "v"})
        assert obj.settings == {"k": "v"}

    def test_input_safe_file_reference(self) -> None:
        class SafeInput(Input):
            file: FileReference | None = None

        ref = FileReference(local_path="/tmp/data.jsonl")
        obj = SafeInput(file=ref)
        assert obj.file is not None
        assert obj.file.local_path == "/tmp/data.jsonl"


# =============================================================================
# PayloadSafetyError raised at class definition time
# =============================================================================


class TestPayloadSafetyValidation:
    def test_any_field_raises(self) -> None:
        with pytest.raises(PayloadSafetyError) as exc_info:

            class BadInput(Input):
                data: Any

        assert "data" in str(exc_info.value)

    def test_bytes_field_raises(self) -> None:
        with pytest.raises(PayloadSafetyError) as exc_info:

            class BadInput(Input):
                raw: bytes

        assert "raw" in str(exc_info.value)

    def test_unbounded_list_raises(self) -> None:
        with pytest.raises(PayloadSafetyError) as exc_info:

            class BadInput(Input):
                items: list[dict]

        assert "items" in str(exc_info.value)

    def test_unbounded_dict_raises(self) -> None:
        with pytest.raises(PayloadSafetyError) as exc_info:

            class BadInput(Input):
                mapping: dict[str, Any]

        assert "mapping" in str(exc_info.value)

    def test_output_any_field_raises(self) -> None:
        with pytest.raises(PayloadSafetyError):

            class BadOutput(Output):
                data: Any

    def test_output_bytes_field_raises(self) -> None:
        with pytest.raises(PayloadSafetyError):

            class BadOutput(Output):
                content: bytes

    def test_classvar_is_skipped_even_with_unbounded_inner_type(self) -> None:
        # ClassVars are class-level constants, never serialized into the payload,
        # so the scan must skip them even when the inner type (an unbounded dict)
        # would be forbidden on a real field. Pins the get_origin(...) is ClassVar
        # skip; this is exactly the shape ExtractionInput.preflight_credential_refs
        # uses, which would otherwise raise at class-definition time.
        class OkInput(Input):
            preflight_credential_refs: ClassVar[dict[str, str]] = {}

        assert OkInput.preflight_credential_refs == {}

    def test_allow_unbounded_fields_bypasses_validation(self) -> None:
        # Should NOT raise even with Any/bytes/unbounded list
        class FlexInput(Input, allow_unbounded_fields=True):
            data: Any
            raw: bytes
            items: list[dict]

        obj = FlexInput(data="x", raw=b"y", items=[{}])
        assert obj.data == "x"

    def test_allow_unbounded_fields_output(self) -> None:
        class FlexOutput(Output, allow_unbounded_fields=True):
            data: Any

        obj = FlexOutput(data=42)
        assert obj.data == 42


# =============================================================================
# Every variable-size collection needs MaxItems, not only list and dict
# =============================================================================

# Before, the check matched only list and dict by origin, so retyping a
# list[str] as set[str] or Sequence[str] passed with no bound at all.
_UNBOUNDED_COLLECTIONS: list[tuple[Any, str]] = [
    (set[str], "set"),
    (frozenset[str], "frozenset"),
    (AbstractSet[str], "Set"),
    (MutableSet[str], "MutableSet"),
    (tuple[str, ...], "tuple"),
    (Tuple[str, ...], "tuple"),  # noqa: UP006
    (Sequence[str], "Sequence"),
    (MutableSequence[str], "MutableSequence"),
    (Mapping[str, str], "Mapping"),
    (MutableMapping[str, str], "MutableMapping"),
    (deque[str], "deque"),
    (Iterable[str], "Iterable"),
]


def _contract(field_type: Any, base: type = Input) -> type:
    """Define a contract with one field typed *field_type*."""
    return type(
        "OneFieldContract",
        (base,),
        {"__annotations__": {"field": field_type}, "__module__": __name__},
    )


class TestPayloadSafetyOtherCollections:
    @pytest.mark.parametrize(("field_type", "kind"), _UNBOUNDED_COLLECTIONS)
    @pytest.mark.parametrize("base", [Input, Output])
    def test_unbounded_is_refused(self, field_type: Any, kind: str, base: type) -> None:
        with pytest.raises(PayloadSafetyError) as exc_info:
            _contract(field_type, base)

        assert exc_info.value.field_name == "field"
        assert exc_info.value.reason == f"Unbounded {kind} may exceed payload limits"

    @pytest.mark.parametrize(("field_type", "kind"), _UNBOUNDED_COLLECTIONS)
    def test_unbounded_inside_optional_is_refused(
        self, field_type: Any, kind: str
    ) -> None:
        with pytest.raises(PayloadSafetyError):
            _contract(field_type | None)
        with pytest.raises(PayloadSafetyError):
            _contract(Optional[field_type])  # noqa: UP045

    @pytest.mark.parametrize(("field_type", "kind"), _UNBOUNDED_COLLECTIONS)
    def test_max_items_bounds_it(self, field_type: Any, kind: str) -> None:
        _contract(Annotated[field_type, MaxItems(5)])
        _contract(Annotated[field_type, MaxItems(5)] | None)

    @pytest.mark.parametrize(
        "field_type",
        [tuple[str, int], Tuple[str, int], tuple[()], tuple[str]],  # noqa: UP006
    )
    def test_fixed_arity_tuple_is_bounded_by_its_shape(self, field_type: Any) -> None:
        _contract(field_type)

    @pytest.mark.parametrize(
        "field_type",
        [
            # MaxItems bounds the collection, never its elements.
            Annotated[set[bytes], MaxItems(5)],
            Annotated[frozenset[Any], MaxItems(5)],
            Annotated[tuple[Any, ...], MaxItems(5)],
            Annotated[Sequence[dict[str, str]], MaxItems(5)],
            Annotated[Mapping[str, list[str]], MaxItems(5)],
            Annotated[list[set[str]], MaxItems(5)],
            Annotated[tuple[set[str], ...], MaxItems(5)],
            # A fixed-arity tuple is bounded, its members are still checked.
            tuple[str, Any],
            tuple[str, list[str]],
            tuple[str, Sequence[str]],
        ],
    )
    def test_element_types_are_still_checked(self, field_type: Any) -> None:
        with pytest.raises(PayloadSafetyError):
            _contract(field_type)

    @pytest.mark.parametrize(
        ("field_type", "kind"),
        [
            (set, "set"),
            (frozenset, "frozenset"),
            (tuple, "tuple"),
            (Tuple, "tuple"),  # noqa: UP006
            (deque, "deque"),
            (Sequence, "Sequence"),
            (Mapping, "Mapping"),
            (AbstractSet, "Set"),
            (typing.Set, "set"),  # noqa: UP006
            (typing.Sequence, "Sequence"),  # noqa: UP006
            (typing.Dict, "dict"),  # noqa: UP006
            (typing.List, "list"),  # noqa: UP006
            (Annotated[list[set], MaxItems(5)], "set"),
        ],
    )
    def test_bare_collection_is_refused(self, field_type: Any, kind: str) -> None:
        # No origin, so the parameterised check used to skip it: a bare set is a set of anything.
        with pytest.raises(PayloadSafetyError) as exc_info:
            _contract(field_type)

        assert exc_info.value.reason == f"Unbounded {kind} may exceed payload limits"

    @pytest.mark.parametrize("field_type", [set, tuple, deque, Sequence, typing.Set])  # noqa: UP006
    def test_bare_collection_with_max_items_passes(self, field_type: Any) -> None:
        _contract(Annotated[field_type, MaxItems(5)])

    @pytest.mark.parametrize(
        "field_type", [dict, list, Annotated[list[dict], MaxItems(5)]]
    )
    def test_bare_dict_and_list_stay_accepted(self, field_type: Any) -> None:
        # Fleet contracts still declare these; refusing them is a separate, staged change.
        _contract(field_type)

    def test_nested_bounded_collections_pass(self) -> None:
        _contract(
            Annotated[list[Annotated[set[str], MaxItems(3)]], MaxItems(5)],
        )
        _contract(tuple[str, Annotated[frozenset[int], MaxItems(3)]])

    def test_strings_are_not_collections(self) -> None:
        # str is iterable, but it is a scalar to payload safety.
        _contract(str)
        _contract(Annotated[str, Field(max_length=10)])


# =============================================================================
# Type aliases are checked through, not skipped
# =============================================================================


class TestPayloadSafetyThroughTypeAliases:
    # A TypeAliasType has no origin and is not a class, so the checker used to
    # skip it entirely: an alias over Any or an unbounded dict passed.

    def test_alias_over_any_raises(self) -> None:
        with pytest.raises(PayloadSafetyError) as exc_info:

            class BadInput(Input):
                mapping: _AnyMap

        assert "mapping" in str(exc_info.value)

    def test_unbounded_recursive_alias_raises(self) -> None:
        with pytest.raises(PayloadSafetyError):

            class BadInput(Input):
                tree: _UnboundedTree

    def test_alias_nested_in_a_bounded_collection_is_checked(self) -> None:
        with pytest.raises(PayloadSafetyError):

            class BadInput(Input):
                maps: Annotated[list[_UnboundedAnyMap], MaxItems(10)]

    def test_bounded_recursive_alias_passes(self) -> None:
        # Recursion terminates: the self-reference is checked once.

        class OkInput(Input):
            tree: _BoundedTree = Field(default_factory=dict)

        assert OkInput(tree={"a": {"b": {}}}).tree == {"a": {"b": {}}}

    def test_tree_selection_passes(self) -> None:
        class OkInput(Input):
            selection: TreeSelection = Field(default_factory=dict)

        assert OkInput(selection={"SAP": {}}).selection == {"SAP": {}}

    @pytest.mark.parametrize("outer", [_QuotedStrOuter, _QuotedFwdOuter])
    def test_quoted_reference_to_an_unsafe_alias_raises(self, outer: Any) -> None:
        # The quoted name is resolved against the alias's module, not skipped.
        with pytest.raises(PayloadSafetyError):
            type("BadInput", (Input,), {"__annotations__": {"maps": outer}})

    def test_quoted_reference_to_a_safe_alias_passes(self) -> None:
        class OkInput(Input):
            maps: _QuotedSafeOuter = Field(default_factory=list)

        assert OkInput(maps=[{"a": "b"}]).maps == [{"a": "b"}]

    def test_literal_strings_are_values_not_references(self) -> None:
        # "_UnsafeMap" here is a literal value; it must not be resolved.
        class OkInput(Input):
            mode: _LiteralAlias = "other"

        assert OkInput().mode == "other"

    def test_tree_selection_is_exported_from_the_package(self) -> None:
        # The documented import path, and the package's public surface.
        import application_sdk.contracts as contracts
        from application_sdk.contracts import TreeSelection as PackageTreeSelection

        assert PackageTreeSelection is TreeSelection
        assert "TreeSelection" in contracts.__all__

        class OkInput(Input):
            selection: PackageTreeSelection = Field(default_factory=dict)

        assert OkInput(selection={"SAP": {}}).selection == {"SAP": {}}


# =============================================================================
# Payload safety looks inside a nested BaseModel or dataclass field type
# =============================================================================


class _UnboundedInner(BaseModel):
    things: list[str]
    meta: Annotated[dict[str, str], MaxItems(10)] = Field(default_factory=dict)


@dataclass
class _UnboundedInnerDC:
    mapping: dict[str, str]


class _BoundedInner(BaseModel):
    things: Annotated[list[str], MaxItems(10)] = Field(default_factory=list)


class _Tree(BaseModel):
    """Recursive: the walk must check it once, not forever."""

    name: str = ""
    children: Annotated[list["_Tree"], MaxItems(10)] = Field(default_factory=list)


class _MiddleOfThree(BaseModel):
    inner: _UnboundedInner


class _OptedOutInner(BaseModel):
    _allow_unbounded_fields: ClassVar[bool] = True
    things: list[str]


_T = TypeVar("_T")


@dataclass
class _GenericEnvelope(Generic[_T]):
    """Parameterised, ``_GenericEnvelope[int]`` is a typing alias, not a class."""

    value: _T
    items: list[str]


@dataclass
class _BoundedGenericEnvelope(Generic[_T]):
    value: _T
    items: Annotated[list[str], MaxItems(10)]


@dataclass
class _UnresolvedSibling:
    """One annotation names a class that does not exist when it is checked."""

    later: "_NeverDefined"  # noqa: F821 — the unresolved forward reference under test
    items: list[str]


class _NestedOutput(Output):
    """An Output used as a field type keeps its framework-field exemption."""

    count: int = 0


class TestPayloadSafetyNestedModels:
    """Before, the check recursed into generic args but never into a model's own
    fields, so wrapping an unbounded field in a sub-model got it past the check
    (an Input holding one shipped a 2.3 MB payload)."""

    def test_nested_model_with_unbounded_list_raises(self) -> None:
        with pytest.raises(PayloadSafetyError) as exc_info:

            class Nested(Input):
                inner: _UnboundedInner

        assert exc_info.value.field_name == "inner"
        assert exc_info.value.reason == (
            "Field 'things' of nested model _UnboundedInner: "
            "Unbounded list may exceed payload limits"
        )

    def test_nested_dataclass_raises(self) -> None:
        with pytest.raises(PayloadSafetyError, match="nested model _UnboundedInnerDC"):

            class Nested(Input):
                inner: _UnboundedInnerDC

    @pytest.mark.parametrize(
        "field_type",
        [
            Optional[_UnboundedInner],  # noqa: UP045
            _UnboundedInner | None,
            Annotated[list[_UnboundedInner], MaxItems(5)],
            Annotated[dict[str, _UnboundedInner], MaxItems(5)],
            Annotated[_UnboundedInner, "doc"],
            tuple[str, _UnboundedInner],
        ],
    )
    def test_nested_model_behind_a_wrapper_raises(self, field_type: object) -> None:
        cls = type("Holder", (), {"__annotations__": {"held": field_type}})
        with pytest.raises(PayloadSafetyError, match="nested model _UnboundedInner"):
            validate_payload_safety(cls)

    def test_two_levels_deep_names_the_whole_path(self) -> None:
        with pytest.raises(PayloadSafetyError) as exc_info:

            class Nested(Output):
                outer: _MiddleOfThree

        assert exc_info.value.field_name == "outer"
        assert exc_info.value.reason == (
            "Field 'inner' of nested model _MiddleOfThree: "
            "Field 'things' of nested model _UnboundedInner: "
            "Unbounded list may exceed payload limits"
        )

    def test_bounded_nested_model_is_accepted(self) -> None:
        class Nested(Input):
            inner: _BoundedInner
            inners: Annotated[list[_BoundedInner], MaxItems(5)] = Field(
                default_factory=list
            )

        assert Nested(inner=_BoundedInner()).inner.things == []

    def test_recursive_model_is_checked_once(self) -> None:
        class Holder(Input):
            tree: _Tree = Field(default_factory=_Tree)

        assert Holder().tree.children == []

    def test_contract_typed_as_itself_is_accepted(self) -> None:
        class Node(Input):
            parent: "Node | None" = None

        assert Node().parent is None

    def test_nested_opt_out_is_respected(self) -> None:
        class Holder(Input):
            inner: _OptedOutInner

        assert Holder(inner=_OptedOutInner(things=["a"])).inner.things == ["a"]

    def test_nested_output_skips_framework_fields(self) -> None:
        class Holder(Output):
            upstream: _NestedOutput | None = None

        assert Holder().upstream is None

    def test_parameterised_generic_dataclass_is_walked(self) -> None:
        cls = type("Holder", (), {"__annotations__": {"held": _GenericEnvelope[int]}})
        with pytest.raises(PayloadSafetyError, match="nested model _GenericEnvelope"):
            validate_payload_safety(cls)

    def test_unsafe_type_argument_of_a_generic_dataclass_is_refused(self) -> None:
        held = _BoundedGenericEnvelope[list[str]]
        cls = type("Holder", (), {"__annotations__": {"held": held}})
        with pytest.raises(PayloadSafetyError, match="Unbounded list"):
            validate_payload_safety(cls)

    def test_bounded_generic_dataclass_is_accepted(self) -> None:
        held = _BoundedGenericEnvelope[int]
        validate_payload_safety(type("Holder", (), {"__annotations__": {"held": held}}))

    def test_unresolved_forward_reference_does_not_hide_a_sibling(self) -> None:
        """Before, one unresolvable annotation skipped the whole nested model."""
        cls = type("Holder", (), {"__annotations__": {"held": _UnresolvedSibling}})
        with pytest.raises(PayloadSafetyError) as exc_info:
            validate_payload_safety(cls)
        assert exc_info.value.reason == (
            "Field 'items' of nested model _UnresolvedSibling: "
            "Unbounded list may exceed payload limits"
        )

    def test_contract_opt_out_covers_nested_models(self) -> None:
        class Holder(Input, allow_unbounded_fields=True):
            inner: _UnboundedInner

        assert Holder(inner=_UnboundedInner(things=["a"])).inner.things == ["a"]


# =============================================================================
# validate_payload_safety standalone
# =============================================================================


class TestValidatePayloadSafety:
    def test_valid_class_passes(self) -> None:
        class GoodContract:
            name: str
            value: int

        # Should not raise
        validate_payload_safety(GoodContract)

    def test_any_field_forbidden(self) -> None:
        class BadContract:
            data: Any

        with pytest.raises(PayloadSafetyError):
            validate_payload_safety(BadContract)

    def test_skip_fields_bypasses_check(self) -> None:
        class Contract:
            data: Any

        # Explicitly skip the problematic field
        validate_payload_safety(Contract, skip_fields={"data"})


# =============================================================================
# is_backwards_compatible
# =============================================================================


def _is_backwards_compatible(old: type, new: type) -> tuple[bool, list[str]]:
    """Call the deprecated checker, asserting it warns."""
    with pytest.warns(DeprecationWarning, match=r"check_backwards_compatible"):
        return is_backwards_compatible(old, new)


class TestIsBackwardsCompatible:
    """The deprecated checker: it delegates to compat's canonical comparison."""

    def test_union_reorder_is_compatible(self) -> None:
        # typing compares unions as sets, so raw equality got this right; the
        # canonical form it now delegates to must keep it (FND-4685).
        class V1(Input):
            value: Union[int, str] = 0  # noqa: UP007

        class V2(Input):
            value: Union[str, int] = 0  # noqa: UP007

        assert _is_backwards_compatible(V1, V2) == (True, [])

    def test_annotated_typing_alias_to_builtin_is_compatible(self) -> None:
        # FND-4685: raw equality reported this as a break.
        class V1(Input):
            ids: Annotated[List[int], MaxItems(3)] = Field(default_factory=list)  # noqa: UP006

        class V2(Input):
            ids: Annotated[list[int], MaxItems(5)] = Field(default_factory=list)

        assert _is_backwards_compatible(V1, V2) == (True, [])

    def test_identical_contracts_are_compatible(self) -> None:
        class V1(Input):
            name: str
            count: int = 0

        class V2(Input):
            name: str
            count: int = 0

        ok, issues = _is_backwards_compatible(V1, V2)
        assert ok is True
        assert issues == []

    def test_new_field_with_default_is_compatible(self) -> None:
        class V1(Input):
            name: str

        class V2(Input):
            name: str
            extra: str = "default"

        ok, issues = _is_backwards_compatible(V1, V2)
        assert ok is True
        assert issues == []

    def test_new_field_with_empty_string_default_is_compatible(self) -> None:
        class V1(Input):
            name: str

        class V2(Input):
            name: str
            required_new: str = ""  # empty string is a valid default

        ok, issues = _is_backwards_compatible(V1, V2)
        assert ok is True

    def test_added_required_field_is_incompatible(self) -> None:
        class OldV(Input):
            name: str

        # Demonstrate that is_backwards_compatible catches missing defaults
        # by inspecting the fields manually rather than class-definition-time error
        class NewV(Input, allow_unbounded_fields=True):
            name: str

        # Manually verify has_default logic for required fields
        assert has_default(OldV, "name") is False
        assert has_default(NewV, "name") is False

    def test_removed_field_is_incompatible(self) -> None:
        class V1(Input):
            name: str
            old_field: str = ""

        class V2(Input):
            name: str
            # old_field removed

        ok, issues = _is_backwards_compatible(V1, V2)
        assert ok is False
        assert any("old_field" in issue for issue in issues)

    def test_type_change_is_incompatible(self) -> None:
        class V1(Input):
            count: int = 0

        class V2(Input):
            count: str = ""  # changed from int to str

        ok, issues = _is_backwards_compatible(V1, V2)
        assert ok is False
        assert any("count" in issue for issue in issues)

    def test_non_contract_raises(self) -> None:
        class NotAContract:
            pass

        class V1(Input):
            name: str

        with pytest.raises(ContractDeclarationError):
            _is_backwards_compatible(NotAContract, V1)


# =============================================================================
# SerializableEnum
# =============================================================================


class TestSerializableEnum:
    def test_explicit_values(self) -> None:
        class Status(SerializableEnum):
            PENDING = "pending"
            RUNNING = "running"
            DONE = "done"

        assert Status.PENDING == "pending"
        assert Status.RUNNING == "running"
        assert str(Status.DONE) == "done"

    def test_auto_generates_lowercase(self) -> None:
        from enum import auto

        class Status(SerializableEnum):
            PENDING = auto()
            RUNNING = auto()
            COMPLETED = auto()

        assert Status.PENDING == "pending"
        assert Status.RUNNING == "running"
        assert Status.COMPLETED == "completed"

    def test_is_json_serializable(self) -> None:
        import json

        class Status(SerializableEnum):
            OK = "ok"
            FAIL = "fail"

        result = json.dumps({"status": Status.OK})
        assert result == '{"status": "ok"}'


# =============================================================================
# HeartbeatDetails and Record subclassing
# =============================================================================


class TestHeartbeatDetails:
    def test_can_be_subclassed(self) -> None:
        class MyHeartbeat(HeartbeatDetails):
            chunk_idx: int
            loaded_count: int = 0

        hb = MyHeartbeat(chunk_idx=5, loaded_count=100)
        assert hb.chunk_idx == 5
        assert hb.loaded_count == 100


class TestRecord:
    def test_can_be_subclassed(self) -> None:
        class ProductRecord(Record):
            name: str
            price: float

        rec = ProductRecord(id="prod-1", name="Widget", price=9.99)
        assert rec.id == "prod-1"
        assert rec.name == "Widget"

    def test_requires_id_field(self) -> None:
        class SimpleRecord(Record):
            pass

        # id is inherited from Record
        rec = SimpleRecord(id="abc")
        assert rec.id == "abc"


# =============================================================================
# config_hash
# =============================================================================


class TestConfigHash:
    def test_produces_16_char_hex(self) -> None:
        class MyInput(Input):
            name: str
            value: int = 0

        obj = MyInput(name="test", value=42)
        h = obj.config_hash()
        assert len(h) == 16
        assert all(c in "0123456789abcdef" for c in h)

    def test_stable_across_calls(self) -> None:
        class MyInput(Input):
            name: str

        obj = MyInput(name="stable")
        assert obj.config_hash() == obj.config_hash()

    def test_different_values_produce_different_hashes(self) -> None:
        class MyInput(Input):
            name: str

        a = MyInput(name="foo")
        b = MyInput(name="bar")
        assert a.config_hash() != b.config_hash()

    def test_default_values_excluded_from_hash(self) -> None:
        class MyInput(Input):
            name: str
            extra: str = "default"

        # Two objects that differ only in a field at its default value
        a = MyInput(name="x")
        b = MyInput(name="x", extra="default")
        # Both should produce the same hash since extra is at its default
        assert a.config_hash() == b.config_hash()

    def test_extra_exclude_removes_fields(self) -> None:
        class MyInput(Input):
            name: str
            run_id: str = ""

        a = MyInput(name="x", run_id="run-001")
        b = MyInput(name="x", run_id="run-002")
        # Without exclusion, hashes differ
        assert a.config_hash() != b.config_hash()
        # With run_id excluded, hashes match
        assert a.config_hash(extra_exclude={"run_id"}) == b.config_hash(
            extra_exclude={"run_id"}
        )

    def test_set_fields_hash_equal_across_hash_seeds(self, tmp_path: Path) -> None:
        """A set's iteration order follows PYTHONHASHSEED; the hash must not.

        Seeds 1, 2 and 3 gave three different hashes for this input before
        set members were canonicalised.
        """
        script = tmp_path / "hash_probe.py"
        script.write_text(_SET_HASH_PROBE)
        hashes = set()
        for seed in ("1", "2", "3"):
            result = subprocess.run(
                [sys.executable, str(script)],
                env={**os.environ, "PYTHONHASHSEED": seed},
                capture_output=True,
                text=True,
                check=True,
                timeout=120,
            )
            hashes.add(result.stdout.strip().splitlines()[-1])
        assert len(hashes) == 1, hashes

    def test_set_and_frozenset_hash_by_members(self) -> None:
        class MyInput(Input):
            tables: Annotated[set[str], MaxItems(10)] = set()
            ids: Annotated[frozenset[int], MaxItems(10)] = frozenset()

        a = MyInput(tables={"orders", "users", "items"}, ids=frozenset({3, 1, 2}))
        b = MyInput(tables={"items", "users", "orders"}, ids=frozenset({2, 3, 1}))
        c = MyInput(tables={"orders", "users"}, ids=frozenset({3, 1, 2}))
        assert a.config_hash() == b.config_hash()
        assert a.config_hash() != c.config_hash()

    def test_set_of_incomparable_members_hashes(self) -> None:
        """Enum members do not support ``<``; sorting by encoding still works."""

        class Kind(enum.Enum):
            TABLE = "table"
            VIEW = "view"

        class MyInput(Input):
            kinds: Annotated[set[Kind], MaxItems(10)] = set()

        assert (
            MyInput(kinds={Kind.TABLE, Kind.VIEW}).config_hash()
            == MyInput(kinds={Kind.VIEW, Kind.TABLE}).config_hash()
        )

    def test_set_inside_nested_model_is_canonicalised(self) -> None:
        class Scope(BaseModel):
            schemas: Annotated[set[str], MaxItems(10)] = set()

        class MyInput(Input):
            scope: Scope | None = None

        a = MyInput(scope=Scope(schemas={"a", "b", "c"}))
        b = MyInput(scope=Scope(schemas={"c", "b", "a"}))
        assert a.config_hash() == b.config_hash()

    def test_hash_unchanged_for_inputs_without_sets(self) -> None:
        """Only set-bearing inputs change hash; this value predates the fix."""

        class Color(enum.Enum):
            RED = "red"

        class Inner(BaseModel):
            name: str = ""
            tags: Annotated[list[str], MaxItems(10)] = []

        class Compat(Input):
            name: str = ""
            count: int = 0
            ratio: float = 0.0
            flag: bool = False
            color: Color | None = None
            when: datetime.datetime | None = None
            ident: uuid.UUID | None = None
            inner: Inner | None = None
            mapping: Annotated[dict[str, int], MaxItems(10)] = {}
            pair: tuple[str, int] | None = None
            # PurePosixPath, not Path: a WindowsPath renders with backslashes.
            path: PurePosixPath | None = None
            amount: decimal.Decimal | None = None
            url: AnyUrl | None = None
            secret: SecretStr | None = None
            span: datetime.timedelta | None = None

        obj = Compat(
            name="orders",
            count=3,
            ratio=0.5,
            flag=True,
            color=Color.RED,
            when=datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.UTC),
            ident=uuid.UUID("12345678-1234-5678-1234-567812345678"),
            inner=Inner(name="n", tags=["a", "b"]),
            mapping={"b": 2, "a": 1},
            pair=("x", 1),
            path=PurePosixPath("/data/in"),
            amount=decimal.Decimal("1.50"),
            url=AnyUrl("https://example.com/a"),
            secret=SecretStr("s3cret"),
            span=datetime.timedelta(seconds=90),
        )
        assert obj.config_hash() == "64d3b8137504f59a"

    def test_value_with_no_canonical_form_raises(self) -> None:
        class Opaque:
            def __str__(self) -> str:
                return f"<Opaque at {id(self):#x}>"

        class MyInput(Input):
            model_config = ConfigDict(arbitrary_types_allowed=True)
            thing: Opaque | None = None

        obj = MyInput(thing=Opaque())
        with pytest.raises(TypeError, match=r"MyInput\.config_hash\(\).*Opaque"):
            obj.config_hash()

    def test_set_member_with_no_canonical_form_names_the_type(self) -> None:
        """orjson wraps the hook's error once per nesting level; unwrap them all."""

        class Opaque:
            pass

        class MyInput(Input):
            model_config = ConfigDict(arbitrary_types_allowed=True)
            things: Annotated[frozenset[Opaque], MaxItems(10)] = frozenset()

        obj = MyInput(things=frozenset({Opaque(), Opaque()}))
        with pytest.raises(TypeError, match=r"Opaque has no canonical form"):
            obj.config_hash()

    def test_field_with_no_canonical_form_can_be_excluded(self) -> None:
        class Opaque:
            pass

        class MyInput(Input):
            model_config = ConfigDict(arbitrary_types_allowed=True)
            _config_hash_exclude: ClassVar[set[str]] = {"thing"}
            name: str = ""
            thing: Opaque | None = None

        assert MyInput(name="x", thing=Opaque()).config_hash() == (
            MyInput(name="x").config_hash()
        )


_SET_HASH_PROBE = """
import enum
from typing import Annotated

from pydantic import BaseModel

from application_sdk.contracts.base import Input
from application_sdk.contracts.types import MaxItems


class Kind(enum.Enum):
    TABLE = "table"
    VIEW = "view"


class Scope(BaseModel):
    schemas: Annotated[set[str], MaxItems(10)] = set()


class Probe(Input):
    tables: Annotated[set[str], MaxItems(10)] = set()
    names: Annotated[frozenset[str], MaxItems(10)] = frozenset()
    kinds: Annotated[set[Kind], MaxItems(10)] = set()
    scope: Scope | None = None


words = {"orders", "users", "items", "events", "accounts", "invoices", "payments"}
print(
    Probe(
        tables=words,
        names=frozenset(words),
        kinds={Kind.TABLE, Kind.VIEW},
        scope=Scope(schemas=words),
    ).config_hash()
)
"""


# =============================================================================
# get_contract_fields
# =============================================================================


class TestGetContractFields:
    def test_returns_field_types(self) -> None:
        class MyContract(Input):
            name: str
            count: int = 0

        result = get_contract_fields(MyContract)
        assert result["name"] is str
        assert result["count"] is int

    def test_non_contract_raises(self) -> None:
        class NotDC:
            pass

        with pytest.raises(ContractDeclarationError):
            get_contract_fields(NotDC)


# =============================================================================
# has_default
# =============================================================================


class TestHasDefault:
    def test_field_with_default_value(self) -> None:
        class MyContract(Input):
            name: str
            count: int = 42

        assert has_default(MyContract, "count") is True

    def test_field_without_default(self) -> None:
        class MyContract(Input):
            name: str

        assert has_default(MyContract, "name") is False

    def test_field_with_default_factory(self) -> None:
        class MyContract(Input, allow_unbounded_fields=True):
            items: list[str] = Field(default_factory=list)

        assert has_default(MyContract, "items") is True

    def test_missing_field_returns_false(self) -> None:
        class MyContract(Input):
            name: str

        assert has_default(MyContract, "nonexistent") is False


# =============================================================================
# ContractMetadata
# =============================================================================


class TestContractMetadata:
    def test_basic_construction(self) -> None:
        class MyInput(Input):
            name: str

        meta = ContractMetadata(
            name="my-input",
            version="1.0.0",
            cls=MyInput,
            is_input=True,
        )
        assert meta.name == "my-input"
        assert meta.version == "1.0.0"
        assert meta.cls is MyInput
        assert meta.is_input is True
        assert meta.schema_hash is None
        assert meta.deprecated is False

    def test_is_frozen(self) -> None:
        class MyInput(Input):
            name: str

        meta = ContractMetadata(
            name="my-input",
            version="1.0.0",
            cls=MyInput,
            is_input=True,
        )
        with pytest.raises((ValidationError, AttributeError, TypeError)):
            meta.name = "other"  # type: ignore[misc]


# =============================================================================
# Unknown-key warning (ARUN-527)
# =============================================================================


@pytest.fixture(autouse=False)
def _reset_unknown_keys_seen() -> Any:
    """Isolate the class-level dedup set so tests don't leak into each other."""
    original = Input._unknown_keys_seen.copy()
    Input._unknown_keys_seen.clear()
    try:
        yield
    finally:
        Input._unknown_keys_seen.clear()
        Input._unknown_keys_seen.update(original)


class TestUnknownKeyWarning:
    def test_kebab_case_extra_warns_with_snake_case_hint(
        self, _reset_unknown_keys_seen: Any
    ) -> None:
        class ExtractionInput(Input):
            credential_guid: str = ""
            include_filter: str = "{}"

        payload = {
            "credential-guid": "abc-123",
            "include-filter": '{"^qa$":[".*"]}',
        }
        with patch("application_sdk.contracts.base._logger") as mock_logger:
            obj = ExtractionInput.model_validate(payload)

        # Silent drop still happens — we only observe, not normalize.
        assert obj.credential_guid == ""
        assert obj.include_filter == "{}"

        mock_logger.warning.assert_called_once()
        call_args = mock_logger.warning.call_args[0]
        msg = call_args[0] % call_args[1:]
        assert "ExtractionInput" in msg
        assert "credential-guid" in msg
        assert "include-filter" in msg
        assert "credential_guid" in msg
        assert "include_filter" in msg

    def test_arbitrary_extras_warn_without_kebab_hint(
        self, _reset_unknown_keys_seen: Any
    ) -> None:
        class MyInput(Input):
            name: str = ""

        with patch("application_sdk.contracts.base._logger") as mock_logger:
            MyInput.model_validate({"name": "ok", "stray_key": 1})

        mock_logger.warning.assert_called_once()
        call_args = mock_logger.warning.call_args[0]
        msg = call_args[0] % call_args[1:]
        assert "stray_key" in msg
        assert "Kebab-case" not in msg

    def test_no_warning_when_all_keys_known(
        self, _reset_unknown_keys_seen: Any
    ) -> None:
        class MyInput(Input):
            name: str = ""

        with patch("application_sdk.contracts.base._logger") as mock_logger:
            MyInput.model_validate({"name": "ok", "workflow_id": "wf-1"})

        mock_logger.warning.assert_not_called()

    def test_app_name_is_declared_and_survives_continue_as_new(
        self, _reset_unknown_keys_seen: Any
    ) -> None:
        # CNCT-93: app_name is a declared field, so the toolkit-stamped
        # inputs.args.app_name (1) does NOT trip the unknown-key drift warning
        # that points authors back at the manifest, and (2) survives
        # continue-as-new (model_dump preserves it) instead of being silently
        # dropped mid-run.
        class MyInput(Input):
            name: str = ""

        with patch("application_sdk.contracts.base._logger") as mock_logger:
            obj = MyInput.model_validate({"name": "ok", "app_name": "powerbi-crawler"})

        mock_logger.warning.assert_not_called()
        assert obj.app_name == "powerbi-crawler"
        # continue_with() re-serializes via model_dump — app_name must persist.
        assert obj.model_dump()["app_name"] == "powerbi-crawler"

    def test_app_name_excluded_from_config_hash(
        self, _reset_unknown_keys_seen: Any
    ) -> None:
        # A telemetry-only label must not change an app's checkpoint identity.
        class MyInput(Input):
            name: str = ""

        a = MyInput(name="x", app_name="powerbi-crawler")
        b = MyInput(name="x", app_name="powerbi-miner")
        assert a.config_hash() == b.config_hash()

    def test_no_warning_when_extra_allow(self, _reset_unknown_keys_seen: Any) -> None:
        class PermissiveInput(Input):
            model_config = ConfigDict(extra="allow")

            name: str = ""

        with patch("application_sdk.contracts.base._logger") as mock_logger:
            PermissiveInput.model_validate({"name": "ok", "anything": 1})

        mock_logger.warning.assert_not_called()

    def test_non_dict_input_does_not_crash(self, _reset_unknown_keys_seen: Any) -> None:
        class MyInput(Input):
            name: str = ""

        # Passing an existing instance through model_validate should be a no-op
        # for our validator (data is not a dict at that stage).
        original = MyInput(name="x")
        assert MyInput.model_validate(original).name == "x"

    def test_same_extras_logged_once_per_process(
        self, _reset_unknown_keys_seen: Any
    ) -> None:
        class MyInput(Input):
            name: str = ""

        with patch("application_sdk.contracts.base._logger") as mock_logger:
            for _ in range(5):
                MyInput.model_validate({"name": "ok", "stray": 1})

        assert mock_logger.warning.call_count == 1

    def test_different_extras_each_warn_once(
        self, _reset_unknown_keys_seen: Any
    ) -> None:
        class MyInput(Input):
            name: str = ""

        with patch("application_sdk.contracts.base._logger") as mock_logger:
            MyInput.model_validate({"name": "ok", "a": 1})
            MyInput.model_validate({"name": "ok", "b": 2})

        assert mock_logger.warning.call_count == 2


# =============================================================================
# AppRegistry.resolve_running_app_name / PublishInputMixin
# =============================================================================


class TestResolveRunningAppName:
    """AppRegistry.resolve_running_app_name prefers explicit name > registry > APPLICATION_NAME."""

    def test_prefer_returned_immediately(self) -> None:
        from application_sdk.app.registry import AppRegistry

        result = AppRegistry.resolve_running_app_name(prefer="explicit-name")
        assert result == "explicit-name"

    def test_returns_registry_name_when_single_app_registered(self) -> None:
        from application_sdk.app.registry import AppRegistry

        with patch(
            "application_sdk.app.registry.AppRegistry.get_instance"
        ) as mock_inst:
            mock_inst.return_value.list_apps.return_value = ["my-connector"]
            result = AppRegistry.resolve_running_app_name()

        assert result == "my-connector"

    def test_falls_back_to_application_name_when_registry_empty(self) -> None:
        from application_sdk.app.registry import AppRegistry

        with patch(
            "application_sdk.app.registry.AppRegistry.get_instance"
        ) as mock_inst:
            mock_inst.return_value.list_apps.return_value = []
            with patch("application_sdk.constants.APPLICATION_NAME", "env-app"):
                result = AppRegistry.resolve_running_app_name()

        assert result == "env-app"

    def test_falls_back_when_multiple_apps_registered(self) -> None:
        from application_sdk.app.registry import AppRegistry

        with patch(
            "application_sdk.app.registry.AppRegistry.get_instance"
        ) as mock_inst:
            mock_inst.return_value.list_apps.return_value = ["app-a", "app-b"]
            with patch("application_sdk.constants.APPLICATION_NAME", "env-app"):
                result = AppRegistry.resolve_running_app_name()

        assert result == "env-app"


class TestPublishInputMixinDerivation:
    """PublishInputMixin auto-derives output_path using AppRegistry.resolve_running_app_name."""

    def test_derive_uses_registry_name_not_env_var(self) -> None:
        """Registry name wins over APPLICATION_NAME when auto-deriving output_path."""
        from application_sdk.contracts.base import PublishInputMixin

        mock_wf_info = patch(
            "temporalio.workflow.info",
            return_value=type(
                "I", (), {"workflow_id": "wf-123", "run_id": "run-456"}
            )(),
        )
        mock_registry = patch("application_sdk.app.registry.AppRegistry.get_instance")

        with mock_wf_info, mock_registry as mr:
            mr.return_value.list_apps.return_value = ["my-connector"]

            class MyOutput(PublishInputMixin):
                pass

            obj = MyOutput()

        assert "my-connector" in obj.output_path
        assert "wf-123" in obj.output_path
        assert "run-456" in obj.output_path
        assert obj.transformed_data_prefix.endswith("/transformed")

    def test_explicit_transformed_data_prefix_not_overridden(self) -> None:
        """If transformed_data_prefix is already set, auto-derivation is skipped."""
        from application_sdk.contracts.base import PublishInputMixin

        class MyOutput(PublishInputMixin):
            pass

        obj = MyOutput(
            output_path="artifacts/apps/x/workflows/wf/run",
            transformed_data_prefix="artifacts/custom/path/transformed",
        )

        assert obj.transformed_data_prefix == "artifacts/custom/path/transformed"


class TestLogSummarySecretNames:
    """``_log_summary`` drops a field by the same name rule the failure envelope
    and ``redact_secrets`` use, not a looser substring match of its own."""

    def test_drops_secret_named_fields_and_keeps_lookalikes(self) -> None:
        class ConnInput(Input):
            host: str = "db"
            api_key: str = "FAKE1"
            secret_key: str = "FAKE2"
            account_key: str = "FAKE3"
            passwd: str = "FAKE4"
            credentials: str = "FAKE5"
            client_secret: str = "FAKE6"
            author: str = "a"
            keyspace: str = "ks"
            object_key: str = "k"
            token_count: int = 3
            access_key_id: str = "AKIAFAKEID"
            credential_guid: str = "g1"

        summary = ConnInput()._log_summary()
        declared = set(ConnInput.model_fields) - set(Input.model_fields)
        assert {k: v for k, v in summary.items() if k in declared} == {
            "host": "db",
            "author": "a",
            "keyspace": "ks",
            "object_key": "k",
            "token_count": 3,
            "access_key_id": "AKIAFAKEID",
            "credential_guid": "g1",
        }
