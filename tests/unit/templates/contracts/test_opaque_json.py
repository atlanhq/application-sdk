"""Tests for ``OpaqueJson``, FilterTree's bounded opaque sibling (FND-6343).

The corpus below is every value shape four fleet apps' runtimes accept for a
tree-widget field, read from each app's runtime coercion code and its unit
tests. The identifiers are synthetic. ``/validate`` judges a body with the
pydantic model and Heracles with the served JSON schema, so each shape is
checked against both.
"""

from __future__ import annotations

import datetime
import decimal
import math
from typing import Any

import orjson
import pytest
from jsonschema import Draft202012Validator
from pydantic import Field, ValidationError

from application_sdk.contracts.base import (
    Input,
    PayloadSafetyError,
    validate_payload_safety,
)
from application_sdk.templates.contracts import OpaqueJson, sql_metadata
from application_sdk.templates.contracts.sql_metadata import (
    FILTER_TREE_MAX_DEPTH,
    FILTER_TREE_MAX_TOTAL_CHARS,
    OPAQUE_JSON_MAX_CHILDREN,
    OPAQUE_JSON_MAX_DEPTH,
    OPAQUE_JSON_MAX_INT,
    OPAQUE_JSON_MAX_LIST_ITEMS,
    OPAQUE_JSON_MAX_NODES,
    OPAQUE_JSON_MAX_STRING_LENGTH,
    OPAQUE_JSON_MAX_TOTAL_CHARS,
    OPAQUE_JSON_MIN_INT,
)


class _OpaqueInput(Input):
    value: OpaqueJson = Field(default_factory=dict)


_SCHEMA_VALIDATOR = Draft202012Validator(_OpaqueInput.model_json_schema())


def _validate(value: Any) -> Any:
    return _OpaqueInput.model_validate({"value": value}).value


def _validate_json(value: Any) -> Any:
    return _OpaqueInput.model_validate_json(orjson.dumps({"value": value})).value


def _schema_accepts(value: Any) -> bool:
    return _SCHEMA_VALIDATOR.is_valid({"value": value})


def _nested_objects(depth: int) -> Any:
    """A chain of ``depth`` object levels ending in a numeric leaf."""
    value: Any = 1
    for level in range(depth):
        value = {f"k{level}": value}
    return value


def _nested_lists(depth: int) -> Any:
    """A chain of ``depth`` list levels ending in a numeric leaf."""
    value: Any = 1
    for _ in range(depth):
        value = [value]
    return value


_SMUS_TREE = {
    "root": {
        "D|domain-1,RDU|unit-root-1": {
            "DU|unit-1": {"P|project-1": {}},
            "P|project-2": {},
        }
    }
}

# Each app's runtime-accepted values for the field, as (app, value). A value
# that is a dict or a list reaches the app unchanged; a JSON-object or JSON-array
# string is decoded; None and a blank string become {}; any other string is kept
# exactly as posted.
CORPUS: list[tuple[str, Any]] = [
    # AWS SMUS projects include/exclude (runtime: any dict or list is kept as
    # JSON text and read by its filter transformer; any string passes through).
    ("aws-smus", _SMUS_TREE),
    ("aws-smus", _SMUS_TREE["root"]),
    ("aws-smus", {"root": {}}),
    (
        "aws-smus",
        {"root": {"D|domain-1": {"DU|unit-1": {"P|project-1": {"extra": "x"}}}}},
    ),
    ("aws-smus", {"root": {"D|domain-1": {"P|project-1": True, "P|project-2": False}}}),
    ("aws-smus", {"root": {"D|domain-1": {"P|project-1": 1, "P|project-2": 0.5}}}),
    ("aws-smus", {"root": {"D|domain-1": {"UNKNOWN|x": {"P|project-3": None}}}}),
    ("aws-smus", ["P|project-1"]),
    ("aws-smus", orjson.dumps(_SMUS_TREE).decode()),
    ("aws-smus", "{}"),
    ("aws-smus", "[object Object]"),
    ("aws-smus", "{{projects-include-filter}}"),
    ("aws-smus", "{not valid json"),
    ("aws-smus", ""),
    ("aws-smus", None),
    # Anomalo include/exclude organizations (runtime: the keys of an object,
    # the items of a list, a JSON string of either; the form's sentinel, an
    # unsubstituted placeholder, a blank, None or non-JSON mean "none").
    ("anomalo", {"3": {}, "4": {}}),
    ("anomalo", {"2657": {}, "2821": {}}),
    ("anomalo", ["3", 4]),
    ("anomalo", [3, 4]),
    ("anomalo", '["3"]'),
    ("anomalo", '{"1": {}, "2": {}}'),
    ("anomalo", "[object Object]"),
    ("anomalo", "{{include-warehouses}}"),
    ("anomalo", "not json"),
    ("anomalo", ""),
    ("anomalo", None),
    # Fabric include/exclude workspaces (runtime: an object keyed by workspace
    # id with any values, a list of ids, a JSON string of either, null; a blank
    # or a {{...}} placeholder mean "no restriction").
    ("fabric", "{}"),
    ("fabric", ""),
    ("fabric", "   "),
    ("fabric", '{"ws-1": []}'),
    ("fabric", '{"ws-1": ["a", "b"]}'),
    ("fabric", '{"ws-1": {}}'),
    ("fabric", '{"ws-1": {}, "ws-2": {}}'),
    ("fabric", "null"),
    ("fabric", "{{ include_workspaces }}"),
    ("fabric", '["ws-1"]'),
    ("fabric", '[" ws-1 ", "ws-2"]'),
    ("fabric", "[]"),
    ("fabric", {"ws-1": {}}),
    ("fabric", {"ws-1": ["a"]}),
    ("fabric", {"ws-1": 5, "ws-2": True}),
    ("fabric", {}),
    ("fabric", ["ws-1"]),
    ("fabric", None),
    # Databricks SQL warehouse (runtime: any object, a JSON-object string,
    # None, a blank, and the form's "[object Object]").
    ("databricks", {"warehouseId": "wh-1", "config": {}}),
    ("databricks", {"warehouseId": "wh-1", "config": {"retries": 3, "ratio": 0.5}}),
    ("databricks", {"wh-1": {"enabled": True, "size": None}}),
    ("databricks", '{"warehouseId": "wh-1", "config": {}}'),
    ("databricks", "[object Object]"),
    ("databricks", {}),
    ("databricks", ""),
    ("databricks", None),
]


def _expected(value: Any) -> Any:
    """The value the app receives for a posted *value*."""
    if value is None:
        return {}
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return {}
        if stripped[0] in "{[":
            try:
                parsed = orjson.loads(stripped)
            except orjson.JSONDecodeError:
                return value
            if isinstance(parsed, (dict, list)):
                return parsed
    return value


class TestRuntimeCorpus:
    """Every shape the four runtimes accept is accepted by /validate and the schema."""

    @pytest.mark.parametrize(("app", "value"), CORPUS)
    def test_model_accepts_the_value_as_posted(self, app: str, value: Any) -> None:
        assert _validate(value) == _expected(value)

    @pytest.mark.parametrize(("app", "value"), CORPUS)
    def test_model_accepts_the_value_from_json(self, app: str, value: Any) -> None:
        assert _validate_json(value) == _expected(value)

    @pytest.mark.parametrize(("app", "value"), CORPUS)
    def test_served_schema_accepts_the_value(self, app: str, value: Any) -> None:
        assert _schema_accepts(value)

    @pytest.mark.parametrize("sentinel", ["[object Object]", "{{include-filter}}"])
    def test_sentinels_are_kept_verbatim(self, sentinel: str) -> None:
        # The apps disagree on what a sentinel means, so the SDK never rewrites it.
        assert _validate(sentinel) == sentinel

    def test_bool_stays_bool_and_number_strings_stay_strings(self) -> None:
        assert _validate({"a": True, "b": 1, "c": "1", "d": 1.0}) == {
            "a": True,
            "b": 1,
            "c": "1",
            "d": 1.0,
        }
        value = _validate({"a": True, "b": 1})
        assert type(value["a"]) is bool
        assert type(value["b"]) is int

    def test_default_is_an_empty_object(self) -> None:
        assert _OpaqueInput().value == {}

    @pytest.mark.parametrize("scalar", [7, -2.5, True, "text"])
    def test_a_top_level_scalar_is_accepted(self, scalar: Any) -> None:
        assert _validate(scalar) == scalar
        assert _schema_accepts(scalar)


def _one_error_at_the_field(exc: pytest.ExceptionInfo[ValidationError]) -> str:
    errors = exc.value.errors()
    assert len(errors) == 1
    assert errors[0]["loc"] == ("value",)
    return str(errors[0]["msg"])


class TestRefusals:
    """Out-of-bounds and non-JSON values: one error at the field, naming no key."""

    @pytest.mark.parametrize(
        "value",
        [
            {1: "a"},
            {"secret-key": (1, 2)},
            {"secret-key": {1, 2}},
            {"secret-key": b"bytes"},
            {"secret-key": decimal.Decimal("1.5")},
            {"secret-key": datetime.date(2026, 1, 1)},
            {"secret-key": object()},
            {"secret-key": OPAQUE_JSON_MAX_INT + 1},
            {"secret-key": OPAQUE_JSON_MIN_INT - 1},
            {"secret-key": math.nan},
            {"secret-key": math.inf},
            [-math.inf],
            (1, 2),
            {"secret-key": [1, ("tuple",)]},
            _nested_objects(OPAQUE_JSON_MAX_DEPTH + 1),
            _nested_lists(OPAQUE_JSON_MAX_DEPTH + 1),
        ],
    )
    def test_refused(self, value: Any) -> None:
        with pytest.raises(ValidationError) as exc:
            _validate(value)
        message = _one_error_at_the_field(exc)
        assert "secret-key" not in message

    def test_mixed_object_and_list_levels_count_toward_depth(self) -> None:
        value: Any = 1
        for level in range(OPAQUE_JSON_MAX_DEPTH + 1):
            value = [value] if level % 2 else {"k": value}
        with pytest.raises(ValidationError) as exc:
            _validate(value)
        assert "levels" in _one_error_at_the_field(exc)

    def test_deepest_allowed_value_is_accepted(self) -> None:
        assert _validate(_nested_objects(OPAQUE_JSON_MAX_DEPTH)) == _nested_objects(
            OPAQUE_JSON_MAX_DEPTH
        )
        assert _validate(_nested_lists(OPAQUE_JSON_MAX_DEPTH)) == _nested_lists(
            OPAQUE_JSON_MAX_DEPTH
        )

    def test_a_too_deep_json_string_is_refused(self) -> None:
        text = orjson.dumps(_nested_objects(OPAQUE_JSON_MAX_DEPTH + 1)).decode()
        with pytest.raises(ValidationError) as exc:
            _validate(text)
        _one_error_at_the_field(exc)

    def test_a_string_longer_than_the_bound_is_refused_before_decoding(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(sql_metadata, "OPAQUE_JSON_MAX_STRING_LENGTH", 8)
        with pytest.raises(ValidationError) as exc:
            _validate('{"secret-key": 1}')
        assert "characters" in _one_error_at_the_field(exc)

    @pytest.mark.parametrize("payload", ["[1e999]", '{"a": NaN}'])
    def test_non_finite_json_numbers_are_refused_or_kept_as_text(
        self, payload: str
    ) -> None:
        # orjson refuses NaN, so that string is kept as text; 1e999 decodes to
        # infinity, which the bound refuses.
        try:
            parsed = _validate(payload)
        except ValidationError as exc:
            assert len(exc.errors()) == 1
        else:
            assert parsed == payload

    def test_out_of_range_integer_in_json_is_refused(self) -> None:
        body = b'{"value": {"n": 99999999999999999999}}'
        with pytest.raises(ValidationError):
            _OpaqueInput.model_validate_json(body)


class TestShrunkenBounds:
    """Each bound, on a small value, with the module constant shrunk."""

    @pytest.mark.parametrize(
        ("constant", "limit", "value", "fragment"),
        [
            ("OPAQUE_JSON_MAX_CHILDREN", 2, {"a": 1, "b": 2, "c": 3}, "keys"),
            ("OPAQUE_JSON_MAX_LIST_ITEMS", 2, [1, 2, 3], "items"),
            ("OPAQUE_JSON_MAX_NODES", 3, {"a": [1, 2], "b": [3]}, "keys and items"),
            ("OPAQUE_JSON_MAX_STRING_LENGTH", 3, {"a": "four"}, "characters"),
            ("OPAQUE_JSON_MAX_STRING_LENGTH", 3, {"long": 1}, "characters"),
            ("OPAQUE_JSON_MAX_TOTAL_CHARS", 5, {"abc": "def"}, "characters"),
            ("OPAQUE_JSON_MAX_DEPTH", 2, {"a": {"b": {"c": 1}}}, "levels"),
        ],
    )
    def test_bound_is_enforced(
        self,
        monkeypatch: pytest.MonkeyPatch,
        constant: str,
        limit: int,
        value: Any,
        fragment: str,
    ) -> None:
        monkeypatch.setattr(sql_metadata, constant, limit)
        with pytest.raises(ValidationError) as exc:
            _validate(value)
        assert fragment in _one_error_at_the_field(exc)

    @pytest.mark.parametrize(
        ("constant", "limit", "value"),
        [
            ("OPAQUE_JSON_MAX_CHILDREN", 2, {"a": 1, "b": 2}),
            ("OPAQUE_JSON_MAX_LIST_ITEMS", 2, [1, 2]),
            ("OPAQUE_JSON_MAX_NODES", 3, {"a": [1, 2]}),
            ("OPAQUE_JSON_MAX_STRING_LENGTH", 4, {"a": "four"}),
            ("OPAQUE_JSON_MAX_TOTAL_CHARS", 6, {"abc": "def"}),
            ("OPAQUE_JSON_MAX_DEPTH", 2, {"a": {"b": 1}}),
        ],
    )
    def test_value_at_the_bound_is_accepted(
        self, monkeypatch: pytest.MonkeyPatch, constant: str, limit: int, value: Any
    ) -> None:
        monkeypatch.setattr(sql_metadata, constant, limit)
        assert _validate(value) == value


class TestRealBounds:
    def test_bounds_follow_the_filter_tree_budget(self) -> None:
        assert OPAQUE_JSON_MAX_DEPTH == FILTER_TREE_MAX_DEPTH
        assert OPAQUE_JSON_MAX_TOTAL_CHARS == FILTER_TREE_MAX_TOTAL_CHARS
        assert OPAQUE_JSON_MAX_STRING_LENGTH == OPAQUE_JSON_MAX_TOTAL_CHARS
        assert OPAQUE_JSON_MAX_CHILDREN == OPAQUE_JSON_MAX_NODES
        assert OPAQUE_JSON_MAX_LIST_ITEMS == OPAQUE_JSON_MAX_NODES

    def test_no_value_under_the_payload_budget_is_refused_by_size(self) -> None:
        # The cheapest node is a one-digit list item and its comma ("0,"): two
        # bytes. A value with more nodes than the bound is over the budget.
        assert OPAQUE_JSON_MAX_NODES * 2 >= OPAQUE_JSON_MAX_TOTAL_CHARS
        # Every character of a key or string is at least one byte of JSON.
        assert OPAQUE_JSON_MAX_TOTAL_CHARS >= 4 * 1024 * 1024

    def test_large_real_selection_is_accepted(self) -> None:
        value = {f"ws-{i}": {"id": i, "on": True} for i in range(20_000)}
        assert _validate(value) == value


class TestPayloadSafetyAndSchema:
    def test_passes_payload_safety_without_an_opt_out(self) -> None:
        validate_payload_safety(_OpaqueInput)
        assert not getattr(_OpaqueInput, "_allow_unbounded_fields", False)

    def test_payload_safety_still_refuses_an_unbounded_dict(self) -> None:
        with pytest.raises(PayloadSafetyError):

            class _Unbounded(Input):  # pyright: ignore[reportUnusedClass]
                value: dict[str, Any] = Field(default_factory=dict)

    def test_schema_bounds_strings_objects_lists_and_integers(self) -> None:
        node = _OpaqueInput.model_json_schema()["$defs"]["OpaqueJsonNode"]
        branches = {branch.get("type"): branch for branch in node["anyOf"]}
        assert set(branches) == {
            "object",
            "array",
            "string",
            "boolean",
            "integer",
            "number",
            "null",
        }
        assert branches["object"]["maxProperties"] == OPAQUE_JSON_MAX_CHILDREN
        assert branches["object"]["propertyNames"] == {
            "maxLength": OPAQUE_JSON_MAX_STRING_LENGTH
        }
        assert branches["array"]["maxItems"] == OPAQUE_JSON_MAX_LIST_ITEMS
        assert branches["string"]["maxLength"] == OPAQUE_JSON_MAX_STRING_LENGTH
        assert branches["integer"]["minimum"] == OPAQUE_JSON_MIN_INT
        assert branches["integer"]["maximum"] == OPAQUE_JSON_MAX_INT

    def test_schema_leaves_the_integer_range_to_the_model(self) -> None:
        # The number branch takes any JSON number, so the schema never refuses
        # a number the model accepts (1e20 is a float to pydantic but an
        # integer to JSON Schema). The 64-bit range is the model's to enforce.
        assert _SCHEMA_VALIDATOR.is_valid({"value": {"n": 1e20}})
        assert _validate({"n": 1e20}) == {"n": 1e20}
        assert _SCHEMA_VALIDATOR.is_valid({"value": {"n": OPAQUE_JSON_MAX_INT + 1}})
        with pytest.raises(ValidationError):
            _validate({"n": OPAQUE_JSON_MAX_INT + 1})

    def test_schema_refuses_an_oversized_string(self) -> None:
        assert not _SCHEMA_VALIDATOR.is_valid(
            {"value": "x" * (OPAQUE_JSON_MAX_STRING_LENGTH + 1)}
        )
