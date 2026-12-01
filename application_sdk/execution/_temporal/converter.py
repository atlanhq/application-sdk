"""Temporal data converter configuration.

Builds on the official Pydantic converter from ``temporalio.contrib.pydantic``,
which handles Pydantic ``BaseModel`` and dataclasses natively via
``pydantic_core.to_json()`` / ``TypeAdapter.validate_json()``.

The one change: NaN and +/-Infinity keep their value anywhere in a payload.
Pydantic writes a non-finite float as ``null`` unless the model that holds it
sets ``ser_json_inf_nan="constants"``, and a nested model always serializes
with its own class's prebuilt serializer, so neither the SDK contract bases'
``model_config`` nor ``to_json(inf_nan_mode=...)`` reaches a plain
``BaseModel`` nested inside a contract. A ``float`` field there then fails to
decode on the other side, and a ``float | None`` field silently becomes
``None``.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

import temporalio.api.common.v1
from pydantic_core import SchemaSerializer, from_json, to_json
from pydantic_core.core_schema import any_schema
from temporalio.contrib.pydantic import (
    PydanticJSONPlainPayloadConverter,
    PydanticPayloadConverter,
)
from temporalio.converter import (
    CompositePayloadConverter,
    DataConverter,
    DefaultPayloadConverter,
    EncodingPayloadConverter,
    JSONPlainPayloadConverter,
)

from application_sdk import _deprecation

if TYPE_CHECKING:
    from application_sdk.app.base import App


# Dumps any value in Python mode with the serializers ``to_json`` uses: a
# model or dataclass through its own class's serializer, the rest inferred.
_PYTHON_SERIALIZER = SchemaSerializer(any_schema())


def _has_non_finite(value: object) -> bool:
    """Whether a Python-mode dump holds a NaN or +/-Infinity float anywhere."""
    if isinstance(value, float):
        return not math.isfinite(value)
    if isinstance(value, dict):
        return any(_has_non_finite(v) for v in value.values())
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(_has_non_finite(v) for v in value)
    return False


def _restore_non_finite(dumped: object, wire: object) -> object:
    """Put back the non-finite floats that the wire JSON wrote as ``null``.

    *dumped* is the Python-mode dump of the value and *wire* the parsed JSON
    of the same value. Both come from the same serializers, so they have the
    same shape: a ``null`` on the wire where the dump holds a non-finite float
    is a float pydantic nulled. A subtree whose shape differs (a serializer
    that only runs in JSON mode, a set) is left as the wire has it.
    """
    if wire is None:
        if isinstance(dumped, float) and not math.isfinite(dumped):
            return dumped
        return None
    if isinstance(wire, dict) and isinstance(dumped, dict):
        if len(wire) != len(dumped):
            return wire
        restored: dict[str, object] = {}
        # Paired by position: both dumps keep field and key order. A
        # non-string Python key (int, enum) is written as a string on the
        # wire, so only string keys can be compared.
        for (key, wire_value), (dumped_key, dumped_value) in zip(
            wire.items(), dumped.items()
        ):
            if isinstance(dumped_key, str) and dumped_key != key:
                return wire
            restored[key] = _restore_non_finite(dumped_value, wire_value)
        return restored
    if isinstance(wire, list) and isinstance(dumped, (list, tuple)):
        if len(wire) != len(dumped):
            return wire
        return [_restore_non_finite(d, w) for d, w in zip(dumped, wire)]
    return wire


class _NonFiniteFloatJSONPayloadConverter(PydanticJSONPlainPayloadConverter):
    """Pydantic JSON converter that writes NaN and +/-Infinity as JSON tokens.

    The wire bytes are the parent converter's whenever it nulled no
    non-finite float. Otherwise the nulled floats are restored as ``NaN`` /
    ``Infinity`` / ``-Infinity`` tokens, which ``validate_json`` decodes back
    to the same float.
    """

    def to_payload(self, value: object) -> temporalio.api.common.v1.Payload | None:
        """See base class."""
        payload = super().to_payload(value)
        if payload is None or b"null" not in payload.data:
            return payload
        dumped = _PYTHON_SERIALIZER.to_python(value, warnings=False)
        if not _has_non_finite(dumped):
            return payload
        wire = from_json(payload.data, allow_inf_nan=True)
        payload.data = to_json(
            _restore_non_finite(dumped, wire), inf_nan_mode="constants"
        )
        return payload


class _SdkPayloadConverter(PydanticPayloadConverter):
    """Temporal's Pydantic payload converter with non-finite floats kept.

    Same encoding chain as :class:`PydanticPayloadConverter`, with its JSON
    converter replaced by :class:`_NonFiniteFloatJSONPayloadConverter`.
    """

    def __init__(self) -> None:
        json_converter = _NonFiniteFloatJSONPayloadConverter()
        CompositePayloadConverter.__init__(
            self,
            *(
                json_converter if isinstance(c, JSONPlainPayloadConverter) else c
                for c in DefaultPayloadConverter.default_encoding_payload_converters
            ),
        )


_SDK_DATA_CONVERTER = DataConverter(payload_converter_class=_SdkPayloadConverter)
"""The SDK's shared Temporal data converter."""


def create_data_converter(
    additional_converters: list[EncodingPayloadConverter] | None = None,
) -> DataConverter:
    """Return the SDK's Temporal data converter.

    Temporal's Pydantic converter, except that NaN and +/-Infinity keep their
    value at any depth of a payload, including in a nested plain
    ``BaseModel`` (see the module docstring).

    Args:
        additional_converters: Deprecated and ignored. It never worked: on
            temporalio 1.35 (the SDK's floor) building the chain raised
            ``AttributeError``, and on earlier releases the chain had no JSON
            converter, so a dict or ``BaseModel`` payload failed with "no known
            converter". The Pydantic converter already
            handles ``BaseModel``, dataclasses and plain JSON values. Passing
            any value, including an empty list, emits a ``DeprecationWarning``.

    Returns:
        The SDK's shared data converter.

    Example:
        converter = create_data_converter()
        client = await Client.connect("localhost:7233", data_converter=converter)

    .. deprecated:: 3.59
        ``additional_converters`` is ignored. Will be removed in v4.0.0.
    """
    if additional_converters is not None:
        _deprecation.warn_deprecated(
            "create_data_converter(additional_converters=...)",
            "create_data_converter() with no arguments",
            "4.0.0",
            note=(
                "the parameter never produced a working converter and is now "
                "ignored; the Pydantic converter already serialises BaseModel, "
                "dataclass and JSON payloads"
            ),
        )
    return _SDK_DATA_CONVERTER


def create_data_converter_for_app(app_class: type[App]) -> DataConverter:
    """Return the data converter for *app_class*.

    Every app gets the SDK's shared data converter. An app class that
    still declares a ``payload_converters`` attribute, even as ``None``, gets a
    ``DeprecationWarning``: the attribute is ignored, because the chain it fed
    never worked (see :func:`create_data_converter`).

    Args:
        app_class: The App class to create a converter for.

    Returns:
        The SDK's shared data converter.
    """
    # Any declaration warns, including ``payload_converters = None``: the
    # attribute itself is what is deprecated, not only a non-empty value.
    if hasattr(app_class, "payload_converters"):
        _deprecation.warn_deprecated(
            "App.payload_converters",
            "no attribute; remove it from the App class",
            "4.0.0",
            note=(
                "custom payload converters never produced a working converter "
                "and are now ignored; the Pydantic converter already "
                "serialises BaseModel, dataclass and JSON payloads"
            ),
        )
    return create_data_converter()
