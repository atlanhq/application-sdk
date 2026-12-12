"""Golden comparison treats null vs absent and bool/int/float as different values.

Python's ``==`` equates ``True``/``1``, ``False``/``0`` and ``1.0``/``1``, and
``dict.get`` reads a missing key as ``None``. In the Atlas wire format each of
those pairs is two different payloads, so the golden diff must report them.
"""

import copy
import pickle

import pytest

from application_sdk.testing.golden import (
    ABSENT,
    FieldDiff,
    assert_matches_golden,
    diff_golden,
)

QN = "default/db/s/t1"


def asset(**attrs):
    """Build a synthetic asset record."""
    return {"typeName": "Table", "attributes": {"qualifiedName": QN, **attrs}}


# (field, golden value, ours value) — ``ABSENT`` means the key is dropped.
WRONG_VALUE_PAIRS = [
    pytest.param("description", None, ABSENT, id="null-to-absent"),
    pytest.param("description", ABSENT, None, id="absent-to-null"),
    pytest.param("isPartitioned", True, 1, id="true-vs-1"),
    pytest.param("isPartitioned", 1, True, id="1-vs-true"),
    pytest.param("rowCount", 0, False, id="0-vs-false"),
    pytest.param("rowCount", False, 0, id="false-vs-0"),
    pytest.param("sizeBytes", 1.0, 1, id="1.0-vs-1"),
    pytest.param("sizeBytes", 1, 1.0, id="1-vs-1.0"),
]


def _with(field: str, value: object) -> dict:
    return asset() if value is ABSENT else asset(**{field: value})


class TestAssertMatchesGoldenRejectsWrongValues:
    @pytest.mark.parametrize(("field", "golden_value", "ours_value"), WRONG_VALUE_PAIRS)
    def test_raises_naming_the_field(self, field, golden_value, ours_value):
        with pytest.raises(AssertionError) as excinfo:
            assert_matches_golden(
                [_with(field, ours_value)], [_with(field, golden_value)]
            )
        message = str(excinfo.value)
        assert f"attributes.{field}:" in message
        assert f"golden={golden_value!r}" in message
        assert f"ours={ours_value!r}" in message

    @pytest.mark.parametrize(("field", "golden_value", "ours_value"), WRONG_VALUE_PAIRS)
    def test_field_diff_carries_both_values(self, field, golden_value, ours_value):
        report = diff_golden([_with(field, ours_value)], [_with(field, golden_value)])
        (mismatch,) = report.diffs[0].mismatches
        (field_diff,) = mismatch.field_diffs
        assert field_diff.field_path == f"attributes.{field}"
        assert type(field_diff.golden_value) is type(golden_value)
        assert field_diff.golden_value == golden_value
        assert type(field_diff.ours_value) is type(ours_value)
        assert field_diff.ours_value == ours_value


class TestNestedValues:
    def test_bool_inside_a_list_is_not_an_int(self):
        report = diff_golden([asset(flags=[1, 0])], [asset(flags=[True, False])])
        (mismatch,) = report.diffs[0].mismatches
        assert mismatch.field_diffs == (
            FieldDiff(
                field_path="attributes.flags",
                golden_value=[True, False],
                ours_value=[1, 0],
            ),
        )

    def test_null_vs_absent_inside_a_listed_mapping(self):
        report = diff_golden(
            [asset(columns=[{"name": "c1"}])],
            [asset(columns=[{"name": "c1", "comment": None}])],
        )
        (mismatch,) = report.diffs[0].mismatches
        assert mismatch.field_diffs[0].field_path == "attributes.columns"

    def test_nested_mapping_reports_the_leaf_path(self):
        report = diff_golden(
            [asset(customMetadata={"owner": {"rank": 1.0}})],
            [asset(customMetadata={"owner": {"rank": 1}})],
        )
        (mismatch,) = report.diffs[0].mismatches
        (field_diff,) = mismatch.field_diffs
        assert field_diff.field_path == "attributes.customMetadata.owner.rank"


class TestEqualValuesStillPass:
    @pytest.mark.parametrize(
        "value",
        [None, True, False, 0, 1, 1.0, "x", [1, True, None], {"a": [False, 0.0]}],
        ids=repr,
    )
    def test_same_typed_value_matches(self, value):
        assert_matches_golden([asset(field=value)], [asset(field=copy.deepcopy(value))])

    def test_absent_on_both_sides_matches(self):
        assert_matches_golden([asset()], [asset()])


class TestAbsentSentinel:
    def test_is_not_none_and_renders_distinctly(self):
        assert ABSENT is not None
        assert repr(ABSENT) == "<absent>"

    def test_is_a_singleton_across_copy_and_pickle(self):
        assert copy.deepcopy(ABSENT) is ABSENT
        assert pickle.loads(pickle.dumps(ABSENT)) is ABSENT
        assert type(ABSENT)() is ABSENT
