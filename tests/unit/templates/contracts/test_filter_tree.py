"""Tests for ``FilterTree``, the bounded legacy filter-tree type (FND-6212)."""

from __future__ import annotations

from typing import Annotated, Any

import orjson
import pytest
from pydantic import Field, ValidationError

from application_sdk.contracts.base import (
    Input,
    PayloadSafetyError,
    validate_payload_safety,
)
from application_sdk.templates.contracts import ExtractionInput, FilterTree
from application_sdk.templates.contracts.sql_metadata import (
    FILTER_TREE_MAX_CHILDREN,
    FILTER_TREE_MAX_DEPTH,
    FILTER_TREE_MAX_LIST_ITEMS,
    FILTER_TREE_MAX_NODES,
    FILTER_TREE_MAX_STRING_LENGTH,
    FILTER_TREE_MAX_TOTAL_CHARS,
)


class _TreeInput(Input):
    tree: FilterTree = Field(default_factory=dict)


class _TreeExtractionInput(ExtractionInput):
    """An extraction input that retypes the SDK filters, as a generated contract does."""

    include_filter: FilterTree = Field(default_factory=dict)  # pyright: ignore[reportIncompatibleVariableOverride]
    exclude_filter: FilterTree = Field(default_factory=dict)  # pyright: ignore[reportIncompatibleVariableOverride]
    warehouse: FilterTree = Field(default_factory=dict)


def _validate(value: Any) -> Any:
    return _TreeInput.model_validate({"tree": value}).tree


def _nested(depth: int) -> dict[str, Any]:
    """A chain of ``depth`` object levels ending in a ``""`` leaf."""
    tree: Any = ""
    for level in range(depth):
        tree = {f"k{level}": tree}
    return tree


# Every legacy shape: object, list, "*", "" and None leaves, alone and mixed.
LEGACY_SHAPES: list[dict[str, Any]] = [
    {},
    {"^prod$": "*"},
    {"^prod$": ""},
    {"^prod$": None},
    {"^prod$": []},
    {"^prod$": ["^sales$", "^finance$"]},
    {"^prod$": {}},
    {"^prod$": {"^analytics$": None}},
    {"^prod$": {"^analytics$": ""}},
    {"^prod$": {"^analytics$": "*"}},
    {"catA": {"sch1": ["tab1"]}},
    {"^cat$": {"^schema$": {"^table$": ""}}},
    {"warehouseId": "f456abc", "config": {}},
    {"/sql/1.0/warehouses/abc123": {}},
    {
        "^cat$": "*",
        "^db$": ["^s1$"],
        "^lake$": {"^s2$": {"^t$": ""}, "^s3$": None},
    },
]


class TestAcceptsLegacyShapes:
    @pytest.mark.parametrize("shape", LEGACY_SHAPES)
    def test_object_is_kept_unchanged(self, shape: dict[str, Any]) -> None:
        assert _validate(shape) == shape

    @pytest.mark.parametrize("shape", LEGACY_SHAPES)
    def test_json_object_string_is_decoded(self, shape: dict[str, Any]) -> None:
        assert _validate(orjson.dumps(shape).decode()) == shape

    @pytest.mark.parametrize("blank", [None, "", "   ", "{}"])
    def test_none_and_blank_mean_no_filter(self, blank: Any) -> None:
        assert _validate(blank) == {}

    def test_missing_field_defaults_to_empty(self) -> None:
        assert _TreeInput().tree == {}

    def test_value_round_trips_through_json(self) -> None:
        shape = LEGACY_SHAPES[-1]
        dumped = _TreeInput(tree=shape).model_dump_json()
        assert _TreeInput.model_validate_json(dumped).tree == shape

    def test_retyped_extraction_filters_keep_every_level(self) -> None:
        """Overriding the SDK filters with FilterTree keeps the tree as posted.

        ``ExtractionInput``'s own filter coercion (which flattens an APITree
        selection to two levels) applies only to its own field declaration.
        """
        tree = {"^cat$": {"^schema$": {"^table$": ""}}, "^all$": "*"}
        parsed = _TreeExtractionInput.model_validate(
            {"include-filter": tree, "exclude_filter": '{"^tmp$": ["x"]}'}
        )
        assert parsed.include_filter == tree
        assert parsed.exclude_filter == {"^tmp$": ["x"]}

    def test_warehouse_object_shape(self) -> None:
        parsed = _TreeExtractionInput.model_validate(
            {"warehouse": {"warehouseId": "f456abc", "config": {}}}
        )
        assert parsed.warehouse == {"warehouseId": "f456abc", "config": {}}


class TestRejectsOtherShapes:
    @pytest.mark.parametrize(
        "value",
        [
            "[object Object]",
            "not json",
            "{broken: json",
            "[]",
            '["a"]',
            '"str"',
            "5",
            5,
            True,
            ["a"],
            {"a": 1},
            {"a": True},
            {"a": [1]},
            {"a": [None]},
            {"a": [{"b": ""}]},
        ],
    )
    def test_rejected(self, value: Any) -> None:
        with pytest.raises(ValidationError):
            _validate(value)

    @pytest.mark.parametrize(
        "tree",
        [
            {"x'; DROP TABLE t; --": {}},
            {"a": "b;c"},
            {"a": ["b--c"]},
            {"a": {"b": "/* c */"}},
        ],
    )
    def test_sql_unsafe_sequences_are_rejected(self, tree: dict[str, Any]) -> None:
        with pytest.raises(ValidationError, match="SQL-unsafe"):
            _validate(tree)

    def test_error_never_echoes_the_value(self) -> None:
        secret = "s" * (FILTER_TREE_MAX_STRING_LENGTH + 1)
        with pytest.raises(ValidationError) as info:
            _validate({"a": secret})
        # Only the bound is named. (pydantic's own input_value is not part of
        # the 422 body the SDK's validate route builds.)
        assert all(secret not in e["msg"] for e in info.value.errors())


class TestBounds:
    def test_depth_at_limit_is_accepted(self) -> None:
        tree = _nested(FILTER_TREE_MAX_DEPTH)
        assert _validate(tree) == tree

    def test_depth_beyond_limit_is_rejected(self) -> None:
        with pytest.raises(ValidationError, match="deeper than"):
            _validate(_nested(FILTER_TREE_MAX_DEPTH + 1))

    def test_very_deep_tree_is_rejected_without_recursion_error(self) -> None:
        with pytest.raises(ValidationError, match="deeper than"):
            _validate(_nested(5000))

    def test_children_at_limit_are_accepted(self) -> None:
        tree = {f"k{i}": "*" for i in range(FILTER_TREE_MAX_CHILDREN)}
        assert _validate(tree) == tree

    def test_children_beyond_limit_are_rejected(self) -> None:
        tree = {f"k{i}": "*" for i in range(FILTER_TREE_MAX_CHILDREN + 1)}
        with pytest.raises(ValidationError, match="more than .* keys"):
            _validate(tree)

    def test_list_at_limit_is_accepted(self) -> None:
        tree = {"a": [f"s{i}" for i in range(FILTER_TREE_MAX_LIST_ITEMS)]}
        assert _validate(tree) == tree

    def test_list_beyond_limit_is_rejected(self) -> None:
        tree = {"a": [f"s{i}" for i in range(FILTER_TREE_MAX_LIST_ITEMS + 1)]}
        with pytest.raises(ValidationError, match="list has more than"):
            _validate(tree)

    def test_string_at_limit_is_accepted(self) -> None:
        tree = {
            "k" * FILTER_TREE_MAX_STRING_LENGTH: "v" * FILTER_TREE_MAX_STRING_LENGTH
        }
        assert _validate(tree) == tree

    @pytest.mark.parametrize(
        "tree",
        [
            {"k" * (FILTER_TREE_MAX_STRING_LENGTH + 1): "*"},
            {"a": "v" * (FILTER_TREE_MAX_STRING_LENGTH + 1)},
            {"a": ["v" * (FILTER_TREE_MAX_STRING_LENGTH + 1)]},
            {"a": {"b": "v" * (FILTER_TREE_MAX_STRING_LENGTH + 1)}},
        ],
    )
    def test_string_beyond_limit_is_rejected(self, tree: dict[str, Any]) -> None:
        with pytest.raises(ValidationError, match="longer than"):
            _validate(tree)

    def test_total_nodes_beyond_limit_are_rejected(self) -> None:
        # Every object and list is within its own bound; only the total is over.
        per_list = FILTER_TREE_MAX_LIST_ITEMS
        lists = FILTER_TREE_MAX_NODES // per_list + 1
        tree = {f"c{i}": [f"s{j}" for j in range(per_list)] for i in range(lists)}
        with pytest.raises(ValidationError, match="more than .* keys and items"):
            _validate(tree)

    def test_total_nodes_at_limit_are_accepted(self) -> None:
        per_list = FILTER_TREE_MAX_LIST_ITEMS - 1
        lists = FILTER_TREE_MAX_NODES // (per_list + 1)
        tree = {f"c{i}": [f"s{j}" for j in range(per_list)] for i in range(lists)}
        assert _validate(tree) == tree

    def test_total_characters_beyond_limit_are_rejected(self) -> None:
        # Each string within its bound, the node count within its bound.
        length = FILTER_TREE_MAX_STRING_LENGTH
        count = FILTER_TREE_MAX_TOTAL_CHARS // length + 1
        tree = {"a": ["v" * (length - 4) + f"{i:04d}" for i in range(count)]}
        assert count <= FILTER_TREE_MAX_LIST_ITEMS
        with pytest.raises(ValidationError, match="characters"):
            _validate(tree)

    def test_json_string_is_bounded_too(self) -> None:
        payload = orjson.dumps(_nested(FILTER_TREE_MAX_DEPTH + 1)).decode()
        with pytest.raises(ValidationError, match="deeper than"):
            _validate(payload)


class TestPayloadSafety:
    def test_contract_with_filter_tree_needs_no_opt_out(self) -> None:
        validate_payload_safety(_TreeInput)
        validate_payload_safety(_TreeExtractionInput)
        assert not getattr(_TreeInput, "_allow_unbounded_fields", False)

    def test_unbounded_tree_is_refused(self) -> None:
        """Negative control: the same leaf shapes without MaxItems are refused.

        A pydantic ``max_length`` alone does not satisfy the check.
        """
        with pytest.raises(PayloadSafetyError):

            class _Unbounded(Input):
                tree: Annotated[
                    dict[str, list[str] | str | None], Field(max_length=10)
                ] = Field(default_factory=dict)

    def test_json_schema_declares_the_bounds(self) -> None:
        schema = _TreeInput.model_json_schema()
        node = schema["$defs"]["FilterTreeNode"]
        assert node["maxProperties"] == FILTER_TREE_MAX_CHILDREN
        assert node["propertyNames"]["maxLength"] == FILTER_TREE_MAX_STRING_LENGTH
        kinds = node["additionalProperties"]["anyOf"]
        assert {"$ref": "#/$defs/FilterTreeNode"} in kinds
        assert {"type": "null"} in kinds
        array = next(k for k in kinds if k.get("type") == "array")
        assert array["maxItems"] == FILTER_TREE_MAX_LIST_ITEMS


def test_exported_from_templates_contracts() -> None:
    import application_sdk.templates.contracts as contracts

    assert "FilterTree" in contracts.__all__
    assert contracts.FilterTree is FilterTree
