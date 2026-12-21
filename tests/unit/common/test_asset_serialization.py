"""Tests for application_sdk.common.asset_serialization (FND-2056).

The regression these pin: a ``pyatlan_v9`` asset exposes none of
``to_nested_dict`` / ``model_dump`` / ``dict``, so the probe chain this seam
replaced fell through to writing the *raw source record*. The run then
published unmapped source rows as entities and reported SUCCESS.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from unittest.mock import patch

import msgspec
import pytest
from pyatlan.model.enums import EntityStatus
from pyatlan_v9.model.assets import Table
from pydantic import BaseModel, ConfigDict

from application_sdk.clients import sql_typecasters
from application_sdk.common.asset_serialization import (
    ModelDumpAsset,
    NestedBytesAsset,
    NestedDictAsset,
    _json_enc_hook,
    entity_bytes,
    orjson_default,
    raw_record_bytes,
)
from application_sdk.common.entity_envelope import EntityEnvelopePolicy, EnvelopeShape
from application_sdk.common.errors import UnserializableMapperResultError
from application_sdk.common.last_sync import LastSyncDetails

SCHEMA_QN = "default/mysql/1234567890/db/sch"

#: The migration lever, spelled once. Every test that pins pre-FND-2137
#: behaviour goes through this rather than constructing its own, so removing
#: the lever in 4.0 breaks them all at one import.
PYATLAN_ENVELOPE = EntityEnvelopePolicy(shape=EnvelopeShape.PYATLAN)


def _table(name: str = "T1") -> Table:
    return Table.creator(name=name, schema_qualified_name=SCHEMA_QN)


@dataclass
class NestedDictOnly:
    """An asset shape that renders itself as an Atlas nested dict."""

    payload: dict[str, Any]
    connection_name: str | None = None

    def to_nested_dict(self) -> dict[str, Any]:
        return self.payload


@dataclass
class ModelDumpOnly:
    """A pydantic-style asset shape exposing only ``model_dump()``."""

    payload: dict[str, Any]
    connection_name: str | None = None

    def model_dump(self) -> dict[str, Any]:
        return self.payload


@dataclass
class NotAnAsset:
    """The shape the deleted fallback used to swallow."""

    name: str


class Unrenderable:
    """A nested value neither msgspec nor ``_json_enc_hook`` can render.

    Deliberately not a ``dataclass``: msgspec serialises those natively, so
    ``NotAnAsset`` would sail through as a nested value even though it is
    rejected as a mapper *result*.
    """


class CompactBytesAsset:
    """A well-behaved ``NestedBytesAsset``: one compact JSON line."""

    def to_nested_bytes(self) -> bytes:
        return b'{"typeName":"Table","attributes":{}}'


class PrettyPrintingAsset:
    """A ``NestedBytesAsset`` implementer whose encoder indents."""

    def to_nested_bytes(self) -> bytes:
        return b'{\n  "typeName": "Table",\n  "attributes": {}\n}'


class CarriageReturnAsset:
    """The same breach with CRLF line endings."""

    def to_nested_bytes(self) -> bytes:
        return b'{"typeName":"Table"}\r\n{"typeName":"Table"}'


class UnsettableConnectionName:
    """An asset whose ``connection_name`` reads falsy but refuses assignment.

    A frozen or property-backed asset: the getter exists and is empty, so the
    injector reaches the setter, and the setter raises. Losing
    ``connectionName`` there is the deliberate trade-off ``_set_connection_name``
    makes — better than failing a whole transform over an attribute every asset
    type that needs it exposes as settable.
    """

    @property
    def connection_name(self) -> str:
        return ""

    @connection_name.setter
    def connection_name(self, value: str) -> None:
        raise AttributeError("read-only")

    def to_nested_dict(self) -> dict[str, Any]:
        return {"typeName": "Custom", "attributes": {}}


class TestPyatlanV9Asset:
    """to_nested_bytes is the only serialiser a pyatlan_v9 asset has."""

    def test_asset_serialises_to_atlas_wire_shape(self):
        out = msgspec.json.decode(entity_bytes(_table(), entity_type="table"))

        assert out["typeName"] == "Table"
        assert out["attributes"]["qualifiedName"] == f"{SCHEMA_QN}/T1"

    def test_asset_exposes_none_of_the_old_probe_names(self):
        """The regression: the old probe chain wrote ``record`` for this type."""
        asset = _table()

        assert not hasattr(asset, "to_nested_dict")
        assert not hasattr(asset, "model_dump")
        assert not isinstance(asset, dict)
        assert isinstance(asset, NestedBytesAsset)

    def test_bytes_are_jsonl_safe(self):
        """No raw newline, so the caller can write the result as one JSONL line."""
        asset = _table(name="weird\nname\twith control chars")

        assert b"\n" not in entity_bytes(asset)

    def test_pyatlan_lever_passes_the_encoder_output_through_byte_for_byte(self):
        """The migration lever's whole point (FND-2137).

        ``EnvelopeShape.PYATLAN`` exists so a connector whose released output
        is the nested shape can pin it for one cycle. That is worth nothing if
        the pinned output is merely *equivalent* to what it replaced — a
        re-serialised dict reorders keys, which rehashes every entity in
        ``atlan-publish-app``'s diff cache and forces exactly the full
        re-publish the lever exists to defer. So: byte for byte.
        """
        asset = _table()

        out = entity_bytes(asset, envelope=PYATLAN_ENVELOPE)

        assert out == asset.to_nested_bytes()


class TestConnectionNameInjection:
    def test_injected_onto_an_asset_that_left_it_unset(self):
        out = msgspec.json.decode(entity_bytes(_table(), connection_name="my-conn"))

        assert out["attributes"]["connectionName"] == "my-conn"

    def test_mapper_set_value_wins(self):
        asset = _table()
        asset.connection_name = "mapper-chose-this"

        out = msgspec.json.decode(entity_bytes(asset, connection_name="sdk-default"))

        assert out["attributes"]["connectionName"] == "mapper-chose-this"

    def test_empty_connection_name_injects_nothing(self):
        out = msgspec.json.decode(entity_bytes(_table(), connection_name=""))

        assert "connectionName" not in out["attributes"]

    def test_injected_into_a_dict_under_attributes(self):
        out = msgspec.json.decode(
            entity_bytes({"typeName": "Table"}, connection_name="my-conn")
        )

        assert out["attributes"]["connectionName"] == "my-conn"

    def test_existing_dict_value_wins(self):
        payload = {"typeName": "Table", "attributes": {"connectionName": "theirs"}}

        out = msgspec.json.decode(entity_bytes(payload, connection_name="ours"))

        assert out["attributes"]["connectionName"] == "theirs"

    def test_non_dict_attributes_left_alone(self):
        """A malformed ``attributes`` is not something the injector may rewrite."""
        payload: dict[str, Any] = {"typeName": "Table", "attributes": "not-a-dict"}

        out = msgspec.json.decode(entity_bytes(payload, connection_name="ours"))

        assert out["attributes"] == "not-a-dict"

    def test_object_without_the_attribute_is_untouched(self):
        asset = NestedDictOnly(payload={"typeName": "Custom"})
        del asset.connection_name

        assert msgspec.json.decode(entity_bytes(asset, connection_name="c")) == {
            "typeName": "Custom"
        }

    def test_a_raising_setter_loses_the_name_rather_than_the_run(self):
        """Pins the trade-off the ``except (AttributeError, TypeError)`` makes.

        ``test_object_without_the_attribute_is_untouched`` exits at the getter,
        so it never reaches the setter. This one has a getter that reads falsy
        and a setter that raises — the only path that exercises the swallow.
        """
        out = msgspec.json.decode(
            entity_bytes(UnsettableConnectionName(), connection_name="ours")
        )

        assert out["typeName"] == "Custom"
        assert "connectionName" not in out["attributes"]


REAL_GUID = "3f8a1c2e-5b7d-4e9f-a1b2-c3d4e5f6a7b8"
FLATTENED_ENVELOPE = EntityEnvelopePolicy(shape=EnvelopeShape.FLATTENED)
BOTH_ENVELOPES = pytest.mark.parametrize(
    "envelope", [PYATLAN_ENVELOPE, FLATTENED_ENVELOPE], ids=["pyatlan", "flattened"]
)


class WideIntBytesAsset:
    """A ``NestedBytesAsset`` carrying an integer past the 64-bit range."""

    def to_nested_bytes(self) -> bytes:
        return b'{"typeName":"Table","attributes":{"rowCount":18446744073709551616,"name":"t"}}'


class TestWideIntegerInNestedBytes:
    """orjson read a >64-bit integer as a float; the entity must still serialise."""

    def test_flattened_path_writes_the_float_orjson_gave(self):
        out = entity_bytes(WideIntBytesAsset(), envelope=FLATTENED_ENVELOPE)

        assert b"1.8446744073709552e+19" in out
        assert msgspec.json.decode(out)["attributes"]["rowCount"] == float(2**64)

    @pytest.mark.parametrize(
        ("value", "written"),
        [
            (-(2**63) - 1, float(-(2**63) - 1)),
            (-(2**63), -(2**63)),
            (2**64 - 1, 2**64 - 1),
            (2**64, float(2**64)),
        ],
    )
    def test_only_integers_past_the_range_become_floats(self, value, written):
        class IntBytesAsset:
            def to_nested_bytes(self) -> bytes:
                return b'{"typeName":"Table","attributes":{"rowCount":%d}}' % value

        out = msgspec.json.decode(
            entity_bytes(IntBytesAsset(), envelope=FLATTENED_ENVELOPE)
        )

        row_count = out["attributes"]["rowCount"]
        assert row_count == written
        assert type(row_count) is type(written)

    def test_ordinary_digits_in_a_string_are_left_alone(self):
        class LongDigitString:
            def to_nested_bytes(self) -> bytes:
                return b'{"typeName":"Table","attributes":{"name":"123456789012345678901234"}}'

        out = msgspec.json.decode(
            entity_bytes(LongDigitString(), envelope=FLATTENED_ENVELOPE)
        )

        assert out["attributes"]["name"] == "123456789012345678901234"


class TestPlaceholderGuid:
    """FND-2720: pyatlan's ``@init_guid`` random guid never reaches the output.

    It changes on every run, so ``atlan-publish-app``'s whole-entity hash
    classified every entity as DIFF instead of SYNCED.
    """

    @BOTH_ENVELOPES
    def test_creator_placeholder_is_dropped_from_an_asset(self, envelope):
        asset = _table()
        assert asset.guid.startswith("-")  # precondition: creator set one

        out = msgspec.json.decode(entity_bytes(asset, envelope=envelope))

        assert "guid" not in out

    @BOTH_ENVELOPES
    def test_two_runs_of_the_same_asset_serialise_identically(self, envelope):
        assert entity_bytes(_table(), envelope=envelope) == entity_bytes(
            _table(), envelope=envelope
        )

    @BOTH_ENVELOPES
    @pytest.mark.parametrize("placeholder", ["-4838310098206119", "0"])
    def test_placeholder_is_dropped_from_a_dict(self, envelope, placeholder):
        payload = {
            "typeName": "Table",
            "guid": placeholder,
            "attributes": {"qualifiedName": f"{SCHEMA_QN}/T1"},
        }

        out = msgspec.json.decode(entity_bytes(payload, envelope=envelope))

        assert "guid" not in out

    @BOTH_ENVELOPES
    def test_real_guid_on_an_asset_is_kept(self, envelope):
        asset = _table()
        asset.guid = REAL_GUID

        out = msgspec.json.decode(entity_bytes(asset, envelope=envelope))

        assert out["guid"] == REAL_GUID

    @BOTH_ENVELOPES
    def test_real_guid_on_a_dict_is_kept(self, envelope):
        payload = {"typeName": "Table", "guid": REAL_GUID, "attributes": {}}

        out = msgspec.json.decode(entity_bytes(payload, envelope=envelope))

        assert out["guid"] == REAL_GUID

    def test_pyatlan_path_is_the_native_encoder_minus_the_guid(self):
        """Clearing on the asset keeps the fast path: no JSON round-trip."""
        asset = _table()
        expected = _table()
        expected.guid = asset.guid = "-1"  # pin to one placeholder

        out = entity_bytes(asset, envelope=PYATLAN_ENVELOPE)

        expected_dict = msgspec.json.decode(expected.to_nested_bytes())
        del expected_dict["guid"]
        expected_dict["status"] = "ACTIVE"  # FND-3928 default, also on the asset
        assert msgspec.json.decode(out) == expected_dict
        assert out == asset.to_nested_bytes()


class PydanticAsset(BaseModel):
    """A pydantic-v2 asset: unset ``status`` is ``None``, serialised by model_dump."""

    typeName: str = "Legacy"
    status: str | None = None
    attributes: dict[str, Any] = {}


class FrozenPydanticAsset(PydanticAsset):
    """Frozen pydantic: assignment raises ``ValidationError``, a ``ValueError``."""

    model_config = ConfigDict(frozen=True)


class FrozenStatus:
    """An asset whose ``status`` reads falsy but refuses assignment."""

    @property
    def status(self) -> None:
        return None

    def to_nested_dict(self) -> dict[str, Any]:
        return {"typeName": "Custom", "attributes": {}}


class TestDefaultStatus:
    """FND-3928: an unset ``status`` lands on the wire as root ``ACTIVE``.

    Atlas restores a soft-deleted entity on upsert only when the payload
    carries it, so an entity that drops out of one crawl and comes back stays
    DELETED without it.
    """

    @BOTH_ENVELOPES
    def test_pyatlan_v9_unset_becomes_active(self, envelope):
        asset = _table()
        assert asset.status is msgspec.UNSET  # precondition: creator leaves it

        out = msgspec.json.decode(entity_bytes(asset, envelope=envelope))

        assert out["status"] == "ACTIVE"
        assert "status" not in out["attributes"]

    @BOTH_ENVELOPES
    def test_pyatlan_v9_explicit_deleted_wins(self, envelope):
        asset = _table()
        asset.status = EntityStatus.DELETED

        out = msgspec.json.decode(entity_bytes(asset, envelope=envelope))

        assert out["status"] == "DELETED"

    @BOTH_ENVELOPES
    def test_dict_unset_becomes_active_at_the_root(self, envelope):
        payload = {"typeName": "Table", "attributes": {"name": "T1"}}

        out = msgspec.json.decode(entity_bytes(payload, envelope=envelope))

        assert out["status"] == "ACTIVE"
        assert "status" not in out["attributes"]

    @BOTH_ENVELOPES
    def test_dict_explicit_deleted_wins(self, envelope):
        payload = {"typeName": "Table", "status": "DELETED", "attributes": {}}

        out = msgspec.json.decode(entity_bytes(payload, envelope=envelope))

        assert out["status"] == "DELETED"

    @BOTH_ENVELOPES
    def test_pydantic_unset_becomes_active(self, envelope):
        out = msgspec.json.decode(entity_bytes(PydanticAsset(), envelope=envelope))

        assert out["status"] == "ACTIVE"
        assert "status" not in out["attributes"]

    @BOTH_ENVELOPES
    def test_pydantic_explicit_deleted_wins(self, envelope):
        asset = PydanticAsset(status="DELETED")

        out = msgspec.json.decode(entity_bytes(asset, envelope=envelope))

        assert out["status"] == "DELETED"

    def test_serialised_line_carries_root_status(self):
        """The wire bytes themselves, not a re-parsed view of them."""
        assert b'"status":"ACTIVE"' in entity_bytes(_table())

    def test_shape_without_the_field_is_untouched(self):
        asset = NestedDictOnly(payload={"typeName": "Custom"})

        assert msgspec.json.decode(entity_bytes(asset)) == {"typeName": "Custom"}

    def test_unsettable_status_skips_the_default_rather_than_the_run(self):
        out = msgspec.json.decode(entity_bytes(FrozenStatus()))

        assert out == {"typeName": "Custom", "attributes": {}}

    def test_frozen_pydantic_skips_the_default_rather_than_the_run(self):
        out = msgspec.json.decode(entity_bytes(FrozenPydanticAsset()))

        assert out["status"] is None


class TestDispatchOrder:
    def test_nested_dict_shape(self):
        asset = NestedDictOnly(payload={"typeName": "Custom", "attributes": {}})

        assert msgspec.json.decode(entity_bytes(asset))["typeName"] == "Custom"
        assert isinstance(asset, NestedDictAsset)

    def test_model_dump_shape(self):
        asset = ModelDumpOnly(payload={"typeName": "Legacy", "attributes": {}})

        assert msgspec.json.decode(entity_bytes(asset))["typeName"] == "Legacy"
        assert isinstance(asset, ModelDumpAsset)

    def test_nested_encoders_beat_model_dump(self):
        """model_dump yields field names, not the wire shape — it loses ties."""

        @dataclass
        class Both:
            connection_name: str | None = None

            def to_nested_dict(self) -> dict[str, Any]:
                return {"source": "to_nested_dict"}

            def model_dump(self) -> dict[str, Any]:
                return {"source": "model_dump"}

        assert msgspec.json.decode(entity_bytes(Both()))["source"] == "to_nested_dict"

    def test_plain_dict_passthrough(self):
        payload = {"typeName": "Table", "attributes": {"name": "t"}}

        assert msgspec.json.decode(entity_bytes(payload)) == payload


class TestUnserializableResult:
    def test_unknown_type_raises(self):
        with pytest.raises(UnserializableMapperResultError):
            entity_bytes(NotAnAsset(name="x"), entity_type="table")

    def test_error_names_the_type_and_the_entity(self):
        with pytest.raises(UnserializableMapperResultError) as exc:
            entity_bytes(NotAnAsset(name="x"), entity_type="column")

        assert exc.value.observed == "NotAnAsset"
        assert exc.value.location == "column"

    def test_none_raises_rather_than_writing_null(self):
        with pytest.raises(UnserializableMapperResultError):
            entity_bytes(None, entity_type="table")

    def test_a_returned_string_raises(self):
        """A mapper that returned pre-serialised JSON is still a contract breach."""
        with pytest.raises(UnserializableMapperResultError):
            entity_bytes('{"typeName": "Table"}', entity_type="table")

    def test_error_is_not_retryable(self):
        with pytest.raises(UnserializableMapperResultError) as exc:
            entity_bytes(NotAnAsset(name="x"))

        assert exc.value.effective_retryable is False

    def test_str_of_the_error_names_the_type_and_the_entity(self):
        """The structured fields reach a consumer only through the envelope.

        ``AppError.__str__`` returns ``message`` alone, so a static class
        default is all a log line or traceback shows — the operator reading it
        would see neither the offending type nor where it happened.
        """
        with pytest.raises(UnserializableMapperResultError) as exc:
            entity_bytes(NotAnAsset(name="x"), entity_type="column")

        rendered = str(exc.value)
        assert "NotAnAsset" in rendered
        assert "column" in rendered

    def test_str_without_an_entity_type_still_names_the_type(self):
        with pytest.raises(UnserializableMapperResultError) as exc:
            entity_bytes(NotAnAsset(name="x"))

        rendered = str(exc.value)
        assert "NotAnAsset" in rendered
        assert "transforming" not in rendered

    def test_class_default_message_survives_as_a_fallback(self):
        """The raise site interpolates; the class keeps a safe generic default."""
        assert "cannot serialise" in str(UnserializableMapperResultError())


class TestMultiLineNestedBytes:
    """``NestedBytesAsset`` is public API, so its output is checked not trusted.

    The caller writes the returned bytes verbatim and appends one newline. An
    implementer whose encoder pretty-prints would split one entity across
    several JSONL records — well-formed lines, wrong count, no error: the same
    silent, count-passing damage this module exists to remove.
    """

    def test_pretty_printed_bytes_are_refused(self):
        with pytest.raises(UnserializableMapperResultError) as exc:
            entity_bytes(PrettyPrintingAsset(), entity_type="table")

        assert exc.value.observed == "PrettyPrintingAsset"
        assert exc.value.location == "table"
        assert exc.value.effective_retryable is False

    def test_carriage_return_is_refused_too(self):
        with pytest.raises(UnserializableMapperResultError):
            entity_bytes(CarriageReturnAsset(), entity_type="table")

    def test_a_compact_implementer_passes_through_verbatim(self):
        asset = CompactBytesAsset()

        assert entity_bytes(asset) == asset.to_nested_bytes()

    def test_pyatlan_v9_is_single_line(self):
        """The shape that motivated the guard is itself newline-free."""
        assert b"\n" not in entity_bytes(_table())


class TestNestedValueFailures:
    """A supported shape holding a value msgspec cannot render.

    Unwrapped this surfaced as a bare ``TypeError``: the activity still failed
    loudly, but outside the ``DataIntegrityError`` / ``APP_OWNER`` attribution
    the rest of this seam guarantees, so the typed fields the Automation Engine
    reads carried no owner.
    """

    def test_dict_with_an_unrenderable_value_raises_the_typed_error(self):
        payload = {"attributes": {"weird": Unrenderable()}}

        with pytest.raises(UnserializableMapperResultError) as exc:
            entity_bytes(payload, entity_type="table")

        assert exc.value.observed == "Unrenderable"
        assert exc.value.location == "table"
        assert exc.value.effective_retryable is False

    def test_the_message_names_the_nested_type_not_the_container(self):
        with pytest.raises(UnserializableMapperResultError) as exc:
            entity_bytes({"attributes": {"weird": Unrenderable()}})

        assert "Unrenderable" in str(exc.value)

    def test_nested_dict_shape_is_wrapped_too(self):
        asset = NestedDictOnly(payload={"attributes": {"weird": Unrenderable()}})

        with pytest.raises(UnserializableMapperResultError) as exc:
            entity_bytes(asset)

        assert exc.value.observed == "Unrenderable"

    def test_model_dump_shape_is_wrapped_too(self):
        asset = ModelDumpOnly(payload={"attributes": {"weird": Unrenderable()}})

        with pytest.raises(UnserializableMapperResultError):
            entity_bytes(asset)

    def test_the_cause_is_kept_for_the_traceback(self):
        with pytest.raises(UnserializableMapperResultError) as exc:
            entity_bytes({"attributes": {"weird": Unrenderable()}})

        assert isinstance(exc.value.__cause__, TypeError)


def test_sql_wire_bytes_preserve_nested_driver_values():
    row = {
        "v": [
            Decimal("9007199254740993"),
            b"hello",
            Decimal("1.50"),
            datetime(2026, 1, 1, tzinfo=UTC),
        ]
    }
    assert (
        raw_record_bytes(row)
        == b'{"v":[9007199254740993,"hello",1.5,"2026-01-01T00:00:00+00:00"]}\n'
    )


class TestRawRecordBytes:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (float("nan"), "NaN"),
            (float("inf"), "Infinity"),
            (float("-inf"), "-Infinity"),
        ],
    )
    def test_non_finite_float_is_not_null(self, value, expected):
        # msgspec writes a native non-finite float as null without calling
        # default=, which is what SQL NULL looks like.
        assert msgspec.json.decode(raw_record_bytes({"n": value})) == {"n": expected}

    def test_non_finite_float_text_matches_the_decimal_text(self):
        floats = raw_record_bytes(
            {"a": float("nan"), "b": float("inf"), "c": float("-inf")}
        )
        decimals = raw_record_bytes(
            {"a": Decimal("NaN"), "b": Decimal("Infinity"), "c": Decimal("-Infinity")}
        )

        assert floats == decimals

    def test_non_finite_float_inside_nested_values_is_not_null(self):
        record = {"arr": [1.0, float("nan")], "obj": {"x": (float("-inf"),)}}

        out = msgspec.json.decode(raw_record_bytes(record))

        assert out == {"arr": [1.0, "NaN"], "obj": {"x": ["-Infinity"]}}

    def test_non_finite_float_inside_a_dataclass_is_not_null(self):
        # msgspec encodes a dataclass natively, so its float fields never reach
        # default= either.
        @dataclass
        class Point:
            x: float
            y: float

        record = {"p": Point(float("nan"), 1.5), "ps": [Point(2.0, float("inf"))]}

        raw = raw_record_bytes(record)

        assert msgspec.json.decode(raw) == {
            "p": {"x": "NaN", "y": 1.5},
            "ps": [{"x": 2.0, "y": "Infinity"}],
        }
        assert raw == (
            msgspec.json.encode(
                {"p": {"x": "NaN", "y": 1.5}, "ps": [{"x": 2.0, "y": "Infinity"}]},
            )
            + b"\n"
        )

    def test_finite_dataclass_keeps_the_bytes_orjson_writes(self):
        @dataclass
        class Point:
            x: float
            y: float

        record = {"p": Point(0.5, 1.5)}

        assert raw_record_bytes(record) == (
            msgspec.json.encode(
                record,
            )
            + b"\n"
        )

    def test_record_is_not_changed(self):
        nan = float("nan")
        record = {"n": nan, "arr": [nan]}

        raw_record_bytes(record)

        assert record["n"] is nan
        assert record["arr"][0] is nan

    def test_finite_record_keeps_the_bytes_orjson_writes(self):
        record = {"s": "x", "f": 1.5, "i": 3, "b": True, "none": None, "l": [0.1]}

        assert raw_record_bytes(record) == (
            msgspec.json.encode(
                record,
            )
            + b"\n"
        )

    def test_null_stays_null(self):
        assert msgspec.json.decode(raw_record_bytes({"n": None})) == {"n": None}

    def test_decimal_and_bytes_go_through_json_enc_hook(self):
        out = msgspec.json.decode(
            raw_record_bytes(
                {"d": Decimal("NaN"), "b": b"hi", "big": Decimal("1E+400")}
            )
        )

        assert out == {"d": "NaN", "b": "hi", "big": "1E+400"}

    def test_one_line_per_record(self):
        assert raw_record_bytes({"a": 1}).endswith(b"\n")


class TestJsonEncHook:
    def test_decimal_becomes_float(self):
        assert _json_enc_hook(Decimal("1.5")) == 1.5

    @pytest.mark.parametrize("text", ["1.5", "1.50", "0.1", "42", "-0", "1E+2"])
    def test_decimal_a_float_states_exactly_keeps_its_old_bytes(self, text):
        # Values whose float text already says the exact number must not
        # change bytes: raw JSONL feeds change detection between runs.
        assert msgspec.json.encode(
            _json_enc_hook(Decimal(text))
        ) == msgspec.json.encode(float(text))

    def test_decimal_past_2_53_round_trips_to_the_same_integer(self):
        # float() would give 9007199254740992.0 — one digit off.
        value = Decimal("9007199254740993")

        out = msgspec.json.decode(raw_record_bytes({"n": value}))

        assert out["n"] == 9007199254740993
        assert isinstance(out["n"], int)

    def test_decimal_with_more_digits_than_a_float_keeps_them_in_the_text(self):
        value = Decimal("0.12345678901234567890123")

        raw = raw_record_bytes({"n": value})

        assert raw == b'{"n":0.12345678901234567890123}\n'

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (Decimal("9007199254740993"), b'{"n":9007199254740993}'),
            (Decimal("0.12345678901234567890123"), b'{"n":0.12345678901234567890123}'),
            (Decimal("1.5"), b'{"n":1.5}'),
            (Decimal("NaN"), b'{"n":"NaN"}'),
            (b"hello", b'{"n":"hello"}'),
        ],
    )
    def test_legacy_encoders_still_accept_the_deprecated_hooks(self, value, expected):
        # Callers still on orjson pass it as ``default=``; msgspec.Raw is not
        # something orjson can encode, so the hook must hand back a Fragment.
        orjson = pytest.importorskip("orjson")

        from application_sdk.templates.sql_app import _orjson_default

        for hook in (orjson_default, _orjson_default):
            with pytest.warns(DeprecationWarning, match="raw_record_bytes"):
                assert orjson.dumps({"n": value}, default=hook) == expected
        assert msgspec.json.encode({"n": _json_enc_hook(value)}) == expected

    def test_msgspec_never_calls_an_enc_hook_for_decimal_or_bytes(self):
        # Why the hook is private and SQL rows go through raw_record_bytes:
        # msgspec encodes these types natively, so a hook passed as enc_hook
        # is skipped and decimals become strings, bytes become base64.
        row = {"n": Decimal("1.5"), "b": b"hi"}
        hooked = msgspec.json.Encoder(enc_hook=_json_enc_hook).encode(row)

        assert hooked == b'{"n":"1.5","b":"aGk="}'
        assert raw_record_bytes(row) == b'{"n":1.5,"b":"hi"}\n'

    def test_large_decimal_keeps_the_exponent_sign_a_float_gets(self):
        # Decimal("1E+22") reads back exactly as a float; it must be written
        # the way a native float of that size is ("1e+22"), not as "1e22".
        assert raw_record_bytes({"n": Decimal("1E+22")}) == b'{"n":1e+22}\n'
        assert raw_record_bytes({"n": 1e22}) == b'{"n":1e+22}\n'

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("NaN", "NaN"),
            ("sNaN", "sNaN"),
            ("Infinity", "Infinity"),
            ("-Infinity", "-Infinity"),
        ],
    )
    def test_non_finite_decimal_is_not_null(self, text, expected):
        out = msgspec.json.decode(raw_record_bytes({"n": Decimal(text)}))

        assert out["n"] == expected

    def test_decimal_beyond_the_float_range_stays_readable(self):
        # A JSON number this large makes msgspec.json.decode reject the whole line.
        out = msgspec.json.decode(raw_record_bytes({"n": Decimal("1E+400")}))

        assert out["n"] == "1E+400"

    def test_bytes_become_text(self):
        assert _json_enc_hook(b"hello") == "hello"

    def test_bytearray_becomes_text(self):
        assert _json_enc_hook(bytearray(b"hello")) == "hello"

    def test_undecodable_bytes_are_replaced_not_raised(self):
        assert _json_enc_hook(b"\xff") == "�"

    def test_undecodable_bytes_log_the_replacement_warning(self, monkeypatch):
        monkeypatch.setattr(sql_typecasters, "_replacement_total", 0)
        with patch.object(sql_typecasters, "logger") as mock_logger:
            out = _json_enc_hook(b"caf\xe9")

        assert out == "caf�"
        mock_logger.warning.assert_called_once()
        # The offending byte is named; the value's letters are masked.
        args = mock_logger.warning.call_args.args
        assert 0xE9 in args
        assert "caf" not in str(args)

    def test_valid_utf8_bytes_log_nothing(self, monkeypatch):
        monkeypatch.setattr(sql_typecasters, "_replacement_total", 0)
        with patch.object(sql_typecasters, "logger") as mock_logger:
            out = _json_enc_hook("café".encode())

        assert out == "café"
        mock_logger.warning.assert_not_called()

    def test_unknown_type_raises_typeerror_for_the_orjson_protocol(self):
        with pytest.raises(TypeError):
            _json_enc_hook(NotAnAsset(name="x"))

    def test_dict_branch_uses_the_default(self):
        payload = {"attributes": {"rows": Decimal("42"), "blob": b"bin"}}

        out = msgspec.json.decode(entity_bytes(payload))

        assert out["attributes"] == {"rows": 42.0, "blob": "bin"}

    def test_datetime_needs_no_default(self):
        stamp = datetime(2026, 9, 15, 12, 0, tzinfo=UTC)

        out = msgspec.json.decode(entity_bytes({"attributes": {"created": stamp}}))

        assert out["attributes"]["created"] == "2026-09-15T12:00:00+00:00"


# ---------------------------------------------------------------------------
# Framework-injected lastSync* attributes (FND-2097)
# ---------------------------------------------------------------------------
#
# The regression these pin: nothing on the v3 asset-mapper path ever set
# lastSyncRun / lastSyncWorkflowName / lastSyncRunAt. The SDK had the
# primitive, but only the v2 AtlasTransformer called it — so every v3-crawled
# asset lost the "which run last touched this" affordance the legacy Argo
# connectors emitted, and the UI had nothing to show.


DETAILS = LastSyncDetails(
    run="d637c39c-81a0-48b5-bf36-312108e4615c",
    workflow_name="4b9eade4-de53-4b69-9010-2446e0a8f85c",
    run_at_ms=1789000000000,
)


@dataclass
class HandRolledLastSync:
    """A mapper shape that stamped last-sync itself, the wrong way.

    This is what the non-SQL connectors do today: reach for the workflow id
    they were handed, which is the *child* workflow's Temporal id, not the AE
    run. The framework value has to win over it.
    """

    payload: dict[str, Any]
    last_sync_run: str = "child-wf-run"
    last_sync_workflow_name: str = "child-wf-id"
    last_sync_run_at: int = 1

    def to_nested_dict(self) -> dict[str, Any]:
        return self.payload


class NoLastSyncFields:
    """An asset shape that declares none of the three attributes."""

    def to_nested_dict(self) -> dict[str, Any]:
        return {"typeName": "Custom", "attributes": {}}


class UnsettableLastSync:
    """Declares all three fields, then refuses assignment on the first.

    All three, deliberately: a shape missing one is filtered out earlier by
    the ``LastSyncStampable`` check and would never reach the setter, so a
    partial shape here would leave the swallow untested.
    """

    last_sync_workflow_name: str = ""
    last_sync_run_at: int = 0

    @property
    def last_sync_run(self) -> str:
        return ""

    @last_sync_run.setter
    def last_sync_run(self, value: str) -> None:
        raise AttributeError("read-only")

    def to_nested_dict(self) -> dict[str, Any]:
        return {"typeName": "Custom", "attributes": {}}


class TestLastSyncInjection:
    def test_pyatlan_v9_asset_carries_all_three_on_the_wire(self):
        out = msgspec.json.decode(entity_bytes(_table(), last_sync=DETAILS))

        assert out["attributes"]["lastSyncRun"] == DETAILS.run
        assert out["attributes"]["lastSyncWorkflowName"] == DETAILS.workflow_name
        assert out["attributes"]["lastSyncRunAt"] == DETAILS.run_at_ms

    def test_dict_asset_gets_the_atlas_wire_keys(self):
        out = msgspec.json.decode(
            entity_bytes({"typeName": "Table", "attributes": {}}, last_sync=DETAILS)
        )

        assert out["attributes"]["lastSyncRun"] == DETAILS.run
        assert out["attributes"]["lastSyncWorkflowName"] == DETAILS.workflow_name
        assert out["attributes"]["lastSyncRunAt"] == DETAILS.run_at_ms

    def test_dict_without_an_attributes_block_gets_one(self):
        out = msgspec.json.decode(
            entity_bytes({"typeName": "Table"}, last_sync=DETAILS)
        )

        assert out["attributes"]["lastSyncRunAt"] == DETAILS.run_at_ms

    def test_omitting_last_sync_stamps_nothing(self):
        """Default is off: a caller with no run context changes no asset."""
        out = msgspec.json.decode(entity_bytes(_table()))

        assert "lastSyncRun" not in out["attributes"]
        assert "lastSyncWorkflowName" not in out["attributes"]
        assert "lastSyncRunAt" not in out["attributes"]

    def test_framework_value_overwrites_a_hand_rolled_one(self):
        """Unlike connectionName, the mapper is *not* the authority here.

        These are run identity, which the mapper cannot resolve — a connector
        that tries stamps the child workflow's Temporal id, which is not
        clickable back to the AE run.
        """
        asset = HandRolledLastSync(payload={"typeName": "Custom", "attributes": {}})

        entity_bytes(asset, last_sync=DETAILS)

        assert asset.last_sync_run == DETAILS.run
        assert asset.last_sync_workflow_name == DETAILS.workflow_name
        assert asset.last_sync_run_at == DETAILS.run_at_ms

    def test_empty_resolved_values_leave_a_hand_rolled_one_alone(self):
        """Outside Temporal the resolver returns empty run / workflow_name.

        Blanking a value the caller did set would be worse than leaving it:
        the primitive's own rule, kept here so the two cannot diverge.
        """
        asset = HandRolledLastSync(payload={"typeName": "Custom", "attributes": {}})

        entity_bytes(
            asset, last_sync=LastSyncDetails(run="", workflow_name="", run_at_ms=42)
        )

        assert asset.last_sync_run == "child-wf-run"
        assert asset.last_sync_workflow_name == "child-wf-id"
        assert asset.last_sync_run_at == 42

    def test_shape_without_the_fields_is_left_untouched(self):
        """No attribute is invented on an object that does not declare one.

        Its own serialiser would ignore it anyway, and the SDK does not add
        fields to somebody else's model.
        """
        asset = NoLastSyncFields()

        out = msgspec.json.decode(entity_bytes(asset, last_sync=DETAILS))

        assert not hasattr(asset, "last_sync_run")
        assert out["attributes"] == {}

    def test_read_only_asset_does_not_fail_the_transform(self):
        """Same trade-off as connectionName: lose the attribute, keep the run."""
        asset = UnsettableLastSync()

        out = msgspec.json.decode(entity_bytes(asset, last_sync=DETAILS))

        assert out["typeName"] == "Custom"
        # The raise really happened — the setter is reached and swallowed,
        # not skipped by the shape check before it.
        with pytest.raises(AttributeError):
            asset.last_sync_run = "x"

    def test_both_injections_apply_together(self):
        out = msgspec.json.decode(
            entity_bytes(_table(), connection_name="my-conn", last_sync=DETAILS)
        )

        assert out["attributes"]["connectionName"] == "my-conn"
        assert out["attributes"]["lastSyncRun"] == DETAILS.run

    def test_run_at_ms_zero_survives_on_both_paths(self):
        """0 is a value a caller can mean, not an absence.

        The two run-identity *strings* are skipped when empty, so a hand-set
        value survives outside Temporal. ``run_at_ms`` is not: the primitive
        assigns it unconditionally, and ``LastSyncDetails`` documents it as an
        accepted explicit override. A dict path that filtered all three on
        truthiness dropped it on one shape and kept it on the other — the same
        seam disagreeing with itself.
        """
        zero = LastSyncDetails(run="r", workflow_name="w", run_at_ms=0)

        as_dict = msgspec.json.decode(
            entity_bytes({"typeName": "Table"}, last_sync=zero)
        )
        as_asset = msgspec.json.decode(entity_bytes(_table(), last_sync=zero))

        assert as_dict["attributes"]["lastSyncRunAt"] == 0
        assert as_asset["attributes"]["lastSyncRunAt"] == 0
