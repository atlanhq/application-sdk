"""``Exactly`` compares by JSON type at every depth, not only at the top.

The matcher promises ``0`` never matches ``False`` and ``1`` never matches
``True``. That promise used to hold only for a scalar attribute: a list- or
struct-valued one fell through to Python's ``==``, which says ``[True, False]
== [1, 0]``. These tests pin the promise inside containers, and pin that the
matcher and the golden diff share one definition of "equal".
"""

from __future__ import annotations

import pytest

from application_sdk.testing import golden
from application_sdk.testing.harness import expectations
from application_sdk.testing.harness.expectations import Exactly
from application_sdk.testing.parity import comparator


@pytest.mark.parametrize(
    ("expected", "value"),
    [
        pytest.param(True, 1, id="top-level-bool-vs-int"),
        pytest.param([True, False], [1, 0], id="list-of-bools-vs-ints"),
        pytest.param({"a": True}, {"a": 1}, id="struct-bool-vs-int"),
        pytest.param([1, 0], [True, False], id="list-of-ints-vs-bools"),
        pytest.param({"a": [{"b": False}]}, {"a": [{"b": 0}]}, id="nested-deep"),
        pytest.param(1, 1.0, id="top-level-int-vs-float"),
        pytest.param([1], [1.0], id="list-int-vs-float"),
        pytest.param({"a": None}, {}, id="null-vs-missing-key"),
        pytest.param([1, 2], [1, 2, 3], id="list-length"),
    ],
)
def test_type_mismatch_does_not_match(expected: object, value: object) -> None:
    assert not Exactly(expected).matches(present=True, value=value)


@pytest.mark.parametrize(
    ("expected", "value"),
    [
        pytest.param(True, True, id="bool"),
        pytest.param(8, 8, id="int"),
        pytest.param("x", "x", id="str"),
        pytest.param(None, None, id="null"),
        pytest.param([True, False], [True, False], id="list-of-bools"),
        pytest.param({"a": 1, "b": [None]}, {"b": [None], "a": 1}, id="struct"),
        pytest.param(("a", "b"), ["a", "b"], id="tuple-is-a-json-array"),
    ],
)
def test_same_json_value_matches(expected: object, value: object) -> None:
    assert Exactly(expected).matches(present=True, value=value)


def test_absent_never_matches() -> None:
    assert not Exactly(None).matches(present=False, value=None)


def test_matcher_and_golden_share_one_equality() -> None:
    assert expectations._strictly_equal is comparator._strictly_equal
    assert golden._strictly_equal is comparator._strictly_equal
