"""Fixed wire examples from before the msgspec migration."""

from dataclasses import dataclass

import pytest

from application_sdk.common._json_text import ascii_json_text
from application_sdk.common.asset_serialization import raw_record_bytes
from application_sdk.contracts.base import _canonical_json


def test_legacy_numbers_in_text_and_sql_rows() -> None:
    data = {"values": [1e22, 1e-5, 1e-8]}
    assert ascii_json_text(data) == '{"values": [1e+22, 1e-05, 1e-08]}'
    assert raw_record_bytes(data) == b'{"values":[1e+22,0.00001,1e-8]}\n'


def test_hash_sorts_mappings_but_keeps_dataclass_field_order() -> None:
    @dataclass
    class Record:
        z: int
        a: dict[str, int]
        _hidden: int = 1

    data = Record(1, {"z": 2, "a": 3})
    assert _canonical_json(data) == b'{"z":1,"a":{"a":3,"z":2}}'
    assert raw_record_bytes({"data": data}) == b'{"data":{"z":1,"a":{"z":2,"a":3}}}\n'


@pytest.mark.parametrize("value", [-(2**63) - 1, 2**64])
def test_out_of_range_integer_cannot_create_a_new_hash_or_row(value: int) -> None:
    with pytest.raises(TypeError):
        _canonical_json({"key": value})
    with pytest.raises(TypeError):
        raw_record_bytes({"key": value})


def test_row_rejects_keys_that_would_collapse_to_the_same_string() -> None:
    with pytest.raises(TypeError):
        raw_record_bytes({"nested": {1: "first", "1": "second"}})
