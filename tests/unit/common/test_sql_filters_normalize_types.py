"""``normalize_filters`` refuses filter values it cannot map to patterns.

A boolean leaf must never widen or invert scope: ``{"^db$": true}`` used to add
no pattern (an empty include list matches everything) and ``{"^db$": false}``
read as "every schema in db".
"""

from typing import Any

import pytest

from application_sdk.common.sql_filters import normalize_filters, prepare_filters
from application_sdk.common.sql_filters_errors import InvalidSqlFilterValueError

_REFUSED: list[dict[Any, Any]] = [
    {"^db$": True},
    {"^db$": False},
    {"^db$": 1},
    {"^db$": 0},
    {"^db$": 1.5},
    {"^db$": [1]},
    {"^db$": ["^s$", None]},
    {"^db$": [True]},
    {"^db$": {1: {}}},
    {1: []},
]


@pytest.mark.parametrize("is_include", [True, False])
@pytest.mark.parametrize("filter_dict", _REFUSED)
def test_unmappable_value_is_refused(
    filter_dict: dict[Any, Any], is_include: bool
) -> None:
    with pytest.raises(InvalidSqlFilterValueError) as exc:
        normalize_filters(filter_dict, is_include)
    # Names the type only, never the key.
    assert "db" not in str(exc.value)


@pytest.mark.parametrize("leaf", [True, False])
def test_boolean_leaf_is_refused_not_widened(leaf: bool) -> None:
    # Before the fix, {"^db$": true} became ".*" (include everything) and
    # {"^db$": false} became "^db\..*$" (the whole database).
    for include, exclude in (({"^db$": leaf}, {}), ({}, {"^db$": leaf})):
        with pytest.raises(InvalidSqlFilterValueError):
            prepare_filters(include, exclude)  # type: ignore[arg-type]


def test_boolean_leaf_is_refused_after_json_decoding() -> None:
    with pytest.raises(InvalidSqlFilterValueError):
        prepare_filters('{"^db$": true}', "{}")
    with pytest.raises(InvalidSqlFilterValueError):
        prepare_filters("{}", '{"^db$": false}')


@pytest.mark.parametrize(
    ("filter_dict", "expected"),
    [
        ({"^db$": None}, ["^db\\..*$"]),
        ({"^db$": ""}, ["^db\\..*$"]),
        ({"^db$": "*"}, ["^db\\..*$"]),
        ({"^db$": []}, ["^db\\..*$"]),
        ({"^db$": {}}, ["^db\\..*$"]),
        ({"^db$": ["^s1$", "^s2$"]}, ["^db\\.s1$", "^db\\.s2$"]),
        ({"^db$": {"^s1$": {}, "^s2$": None}}, ["^db\\.s1$", "^db\\.s2$"]),
    ],
)
def test_supported_shapes_are_unchanged(
    filter_dict: dict[str, Any], expected: list[str]
) -> None:
    assert normalize_filters(filter_dict, True) == expected
