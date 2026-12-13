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
    {"^prod$": True},
    {"^prod$": False},
    {"^cat$": {"^schema$": True, "^other$": False}},
    {"root": {"D|d1": {"P|p1": True}}, "flag": False, "all": "*"},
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
            {"a": 0},
            {"a": 1.5},
            {"a": [True]},
            {"a": {"b": 1}},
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
            # Deeper than the deny-list helper's own four-level walk.
            {"a": {"b": {"c": {"d": {"e": {"f": "x'y"}}}}}},
            {"a": {"b": {"c": {"d": {"e": {"f'": None}}}}}},
        ],
    )
    def test_sql_unsafe_sequences_are_rejected(self, tree: dict[str, Any]) -> None:
        with pytest.raises(ValidationError, match="SQL-unsafe"):
            _validate(tree)


@pytest.fixture
def small_bounds(monkeypatch: pytest.MonkeyPatch) -> None:
    """Shrink the runtime bounds so each check is exercised on a small tree.

    The real bounds are millions of items (see ``TestRealBounds``); the checks
    read the module constants at call time, so lowering them tests the same
    code on trees a unit test can build.
    """
    from application_sdk.templates.contracts import sql_metadata

    monkeypatch.setattr(sql_metadata, "FILTER_TREE_MAX_DEPTH", 4)
    monkeypatch.setattr(sql_metadata, "FILTER_TREE_MAX_CHILDREN", 10)
    monkeypatch.setattr(sql_metadata, "FILTER_TREE_MAX_LIST_ITEMS", 10)
    monkeypatch.setattr(sql_metadata, "FILTER_TREE_MAX_NODES", 50)
    monkeypatch.setattr(sql_metadata, "FILTER_TREE_MAX_STRING_LENGTH", 16)
    monkeypatch.setattr(sql_metadata, "FILTER_TREE_MAX_TOTAL_CHARS", 100)


@pytest.mark.usefixtures("small_bounds")
class TestBounds:
    def test_depth_at_limit_is_accepted(self) -> None:
        tree = _nested(4)
        assert _validate(tree) == tree

    def test_depth_beyond_limit_is_rejected(self) -> None:
        with pytest.raises(ValidationError, match="deeper than"):
            _validate(_nested(5))

    def test_very_deep_tree_is_rejected_without_recursion_error(self) -> None:
        with pytest.raises(ValidationError, match="deeper than"):
            _validate(_nested(5000))

    def test_children_at_limit_are_accepted(self) -> None:
        tree = {f"k{i}": "*" for i in range(10)}
        assert _validate(tree) == tree

    def test_children_beyond_limit_are_rejected(self) -> None:
        tree = {f"k{i}": "*" for i in range(11)}
        with pytest.raises(ValidationError, match="more than .* keys"):
            _validate(tree)

    def test_list_at_limit_is_accepted(self) -> None:
        tree = {"a": [f"s{i}" for i in range(10)]}
        assert _validate(tree) == tree

    def test_list_beyond_limit_is_rejected(self) -> None:
        tree = {"a": [f"s{i}" for i in range(11)]}
        with pytest.raises(ValidationError, match="list has more than"):
            _validate(tree)

    def test_string_at_limit_is_accepted(self) -> None:
        tree = {"k" * 16: "v" * 16}
        assert _validate(tree) == tree

    @pytest.mark.parametrize(
        "tree",
        [
            {"k" * 17: "*"},
            {"a": "v" * 17},
            {"a": ["v" * 17]},
            {"a": {"b": "v" * 17}},
        ],
    )
    def test_string_beyond_limit_is_rejected(self, tree: dict[str, Any]) -> None:
        with pytest.raises(ValidationError, match="longer than"):
            _validate(tree)

    def test_total_nodes_beyond_limit_are_rejected(self) -> None:
        # Every object and list is within its own bound; only the total is over.
        tree = {f"c{i}": [f"s{j}" for j in range(9)] for i in range(6)}
        with pytest.raises(ValidationError, match="more than .* keys and items"):
            _validate(tree)

    def test_total_nodes_at_limit_are_accepted(self) -> None:
        tree = {f"c{i}": [f"s{j}" for j in range(9)] for i in range(5)}
        assert _validate(tree) == tree

    def test_total_characters_beyond_limit_are_rejected(self) -> None:
        # Each string within its bound, the node count within its bound.
        tree = {"a": ["v" * 12 + f"{i:04d}" for i in range(7)]}
        with pytest.raises(ValidationError, match="characters"):
            _validate(tree)

    def test_json_string_is_bounded_too(self) -> None:
        payload = orjson.dumps(_nested(5)).decode()
        with pytest.raises(ValidationError, match="deeper than"):
            _validate(payload)

    def test_error_never_echoes_the_value(self) -> None:
        secret = "s" * 17
        with pytest.raises(ValidationError) as info:
            _validate({"a": secret})
        # Only the bound is named. (pydantic's own input_value is not part of
        # the 422 body the SDK's validate route builds.)
        assert all(secret not in e["msg"] for e in info.value.errors())


# Temporal's default payload error limit; every workflow input fits in one.
_TEMPORAL_PAYLOAD_LIMIT = 2 * 1024 * 1024


class TestRealBounds:
    """The real bounds refuse nothing a workflow could ever have been started with."""

    def test_each_bound_is_above_the_temporal_payload_limit(self) -> None:
        # A character is at least one byte of JSON; a key or list item at least
        # three (``"",``). A tree breaking any bound serializes above twice the
        # default payload limit, so no stored config that ran can break one.
        assert FILTER_TREE_MAX_TOTAL_CHARS >= 2 * _TEMPORAL_PAYLOAD_LIMIT
        assert FILTER_TREE_MAX_STRING_LENGTH >= FILTER_TREE_MAX_TOTAL_CHARS
        assert 3 * FILTER_TREE_MAX_NODES >= 2 * _TEMPORAL_PAYLOAD_LIMIT
        assert FILTER_TREE_MAX_CHILDREN >= FILTER_TREE_MAX_NODES
        assert FILTER_TREE_MAX_LIST_ITEMS >= FILTER_TREE_MAX_NODES
        assert FILTER_TREE_MAX_DEPTH >= 16

    def test_a_large_catalog_selection_is_accepted(self) -> None:
        # Unity Catalog's documented limits: 1,000 catalogs per metastore and
        # 10,000 schemas per catalog. A catalog with every schema listed, and
        # a thousand catalogs, each well past the previous 1,000-key bound.
        tree: dict[str, Any] = {
            "^big_catalog$": {f"^schema_{i:05d}$": None for i in range(10_000)},
            "^listed$": [f"^schema_{i:05d}$" for i in range(10_000)],
        }
        tree.update({f"^catalog_{i:04d}$": "*" for i in range(1_000)})
        assert _validate(tree) == tree

    def test_a_long_regex_key_is_accepted(self) -> None:
        # A migrated config can carry one long alternation instead of a list.
        key = "^(" + "|".join(f"schema_{i:05d}" for i in range(2_000)) + ")$"
        assert len(key) > 1024
        tree = {"^catalog$": [key]}
        assert _validate(tree) == tree

    def test_a_tree_nested_past_the_depth_bound_is_rejected(self) -> None:
        with pytest.raises(ValidationError, match="deeper than"):
            _validate(_nested(FILTER_TREE_MAX_DEPTH + 1))
        tree = _nested(FILTER_TREE_MAX_DEPTH)
        assert _validate(tree) == tree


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
        assert {"type": "boolean"} in kinds
        array = next(k for k in kinds if k.get("type") == "array")
        assert array["maxItems"] == FILTER_TREE_MAX_LIST_ITEMS


def test_exported_from_templates_contracts() -> None:
    import application_sdk.templates.contracts as contracts

    assert "FilterTree" in contracts.__all__
    assert contracts.FilterTree is FilterTree


class TestBooleanLeaves:
    """A boolean leaf is kept as a bool and adds no node or character to the bounds."""

    def test_bool_leaf_stays_a_bool(self) -> None:
        parsed = _validate({"a": True, "b": {"c": False}})
        assert parsed == {"a": True, "b": {"c": False}}
        assert parsed["a"] is True

    def test_string_true_stays_a_string(self) -> None:
        assert _validate({"a": "true"}) == {"a": "true"}

    def test_bool_leaves_count_only_their_keys(
        self, small_bounds: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import application_sdk.templates.contracts.sql_metadata as sm

        monkeypatch.setattr(sm, "FILTER_TREE_MAX_NODES", 2)
        assert _validate({"a": True, "b": False}) == {"a": True, "b": False}
        with pytest.raises(ValidationError, match="keys and items"):
            _validate({"a": True, "b": False, "c": True})

    def test_bool_leaf_under_the_depth_bound(self) -> None:
        tree: Any = True
        for level in range(FILTER_TREE_MAX_DEPTH):
            tree = {f"k{level}": tree}
        assert _validate(tree) == tree
        with pytest.raises(ValidationError, match="deeper than"):
            _validate({"top": tree})


# A key no 422 body or log line may carry.
_MARK = "PRIVATEKEY"


def _deep(depth: int, leaf: Any) -> Any:
    tree: Any = leaf
    for level in range(depth):
        tree = {f"{_MARK}{level}": tree}
    return tree


# Each refused tree, with the caller's chosen keys on the way to the bad leaf.
_REFUSED_TREES: list[Any] = [
    {_MARK: 1},
    {_MARK: 0},
    {_MARK: 1.5},
    {_MARK: [1]},
    {_MARK: ["ok", None]},
    {_MARK: [True]},
    {_MARK: [{"b": ""}]},
    {_MARK: {"inner": 1}},
    # Many bad leaves: pydantic's own walk would report one error per leaf.
    {f"{_MARK}{i}": i for i in range(50)},
    {_MARK: {f"{_MARK}{i}": [i, None, 2.5] for i in range(20)}},
    _deep(FILTER_TREE_MAX_DEPTH - 1, 7),
    _deep(FILTER_TREE_MAX_DEPTH + 1, ""),
    {_MARK: {"x'y": ""}},
]


def _refusals(model: type[Input], field: str, tree: Any) -> list[Any]:
    errors: list[Any] = []
    for validate in (
        lambda: model.model_validate({field: tree}),
        lambda: model.model_validate_json(orjson.dumps({field: tree})),
    ):
        with pytest.raises(ValidationError) as info:
            validate()
        errors.append(info.value.errors())
    return errors


class TestOneLocatedErrorPerRefusal:
    """Every refusal is one error, at the field, naming no key (L1)."""

    @pytest.mark.parametrize("tree", _REFUSED_TREES)
    @pytest.mark.parametrize(
        ("model", "field"),
        [(_TreeInput, "tree"), (_TreeExtractionInput, "include_filter")],
    )
    def test_single_error_at_the_field(
        self, model: type[Input], field: str, tree: Any
    ) -> None:
        for errors in _refusals(model, field, tree):
            assert len(errors) == 1
            assert errors[0]["loc"] == (field,)
            assert _MARK not in str(errors[0]["loc"])
            assert _MARK not in errors[0]["msg"]

    def test_non_string_key_is_refused(self) -> None:
        with pytest.raises(ValidationError) as info:
            _validate({"a": {1: ""}})
        errors = info.value.errors()
        assert len(errors) == 1
        assert errors[0]["loc"] == ("tree",)
        assert "keys must be strings" in errors[0]["msg"]

    def test_every_shape_error_has_the_same_message(self) -> None:
        messages = set()
        for tree in ({"a": 1}, {"a": [None]}, {"a": {"b": 2.5}}, {1: ""}):
            with pytest.raises(ValidationError) as info:
                _validate(tree)
            messages.add(info.value.errors()[0]["msg"])
        assert len(messages) == 1


class TestRetypedExtractionFilter:
    """An ExtractionInput filter retyped as FilterTree uses FilterTree's bounds (L3).

    ``ExtractionInput``'s inherited deny-list walk stops at four levels; it is
    skipped for a FilterTree field, whose own walk runs the deny-list at every
    level. The regex-syntax check still applies.
    """

    @pytest.mark.parametrize("depth", [5, 6, 10, FILTER_TREE_MAX_DEPTH])
    def test_trees_deeper_than_the_inherited_walk_are_accepted(
        self, depth: int
    ) -> None:
        tree = _nested(depth)
        parsed = _TreeExtractionInput.model_validate({"include_filter": tree})
        assert parsed.include_filter == tree

    def test_depth_bound_still_applies(self) -> None:
        with pytest.raises(ValidationError, match="deeper than"):
            _TreeExtractionInput.model_validate(
                {"include_filter": _nested(FILTER_TREE_MAX_DEPTH + 1)}
            )

    def test_deny_list_applies_below_four_levels(self) -> None:
        tree = _nested(8)
        tree["k7"]["k6"]["k5"]["k4"]["k3"]["k2"] = {"x;y": ""}
        with pytest.raises(ValidationError, match="SQL-unsafe"):
            _TreeExtractionInput.model_validate({"exclude_filter": tree})

    def test_regex_syntax_check_still_applies(self) -> None:
        with pytest.raises(ValidationError, match="unterminated group"):
            _TreeExtractionInput.model_validate({"include_filter": {"^db(": ""}})

    def test_pathological_regex_key_is_a_validation_error(self) -> None:
        key = "(" * 2000 + ")" * 2000
        with pytest.raises(ValidationError, match="nested too deeply") as info:
            _TreeExtractionInput.model_validate({"include_filter": {key: ""}})
        assert len(info.value.errors()) == 1

    def test_other_retypes_keep_the_inherited_deny_list(self) -> None:
        from application_sdk.templates.contracts import TreeSelectionExtractionInput

        class _StrRetyped(ExtractionInput):
            include_filter: str = ""  # pyright: ignore[reportIncompatibleVariableOverride]

        with pytest.raises(ValidationError, match="SQL-unsafe"):
            TreeSelectionExtractionInput.model_validate(
                {"include_filter": {"a": {"b;": {}}}}
            )
        with pytest.raises(ValidationError, match="SQL-unsafe"):
            _StrRetyped.model_validate({"include_filter": "a;b"})
