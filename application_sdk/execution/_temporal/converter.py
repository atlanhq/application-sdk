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

import dataclasses
import math
import typing
from typing import TYPE_CHECKING, Annotated

import temporalio.api.common.v1
from pydantic import BaseModel, PlainSerializer, RootModel, WrapSerializer
from pydantic.fields import FieldInfo
from pydantic_core import from_json, to_json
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


def _holds_non_finite(value: object) -> bool:
    """Whether *value* holds a NaN or +/-Infinity float at any depth."""
    if isinstance(value, float):
        return not math.isfinite(value)
    if isinstance(value, BaseModel):
        extra = value.__pydantic_extra__ or {}
        return any(map(_holds_non_finite, value.__dict__.values())) or any(
            map(_holds_non_finite, extra.values())
        )
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return any(
            _holds_non_finite(getattr(value, f.name)) for f in dataclasses.fields(value)
        )
    if isinstance(value, dict):
        return any(map(_holds_non_finite, value.values()))
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(map(_holds_non_finite, value))
    return False


def _annotation_has_serializer(annotation: object) -> bool:
    """Whether *annotation* carries a ``PlainSerializer`` or ``WrapSerializer``.

    Searched at any depth, so ``list[Annotated[float, PlainSerializer(...)]]``
    counts.
    """
    if typing.get_origin(annotation) is Annotated and any(
        map(_is_serializer, getattr(annotation, "__metadata__", ()))
    ):
        return True
    return any(_annotation_has_serializer(a) for a in typing.get_args(annotation))


def _is_serializer(metadata: object) -> bool:
    return isinstance(metadata, (PlainSerializer, WrapSerializer))


def _custom_serialized_fields(cls: type) -> set[str] | None:
    """The fields of *cls* named by a ``field_serializer``.

    ``None`` when the whole output is the user's: a ``model_serializer``, or
    a ``field_serializer("*")``.
    """
    decorators = getattr(cls, "__pydantic_decorators__", None)
    if decorators is None:
        return set()
    if decorators.model_serializers:
        return None
    custom: set[str] = set()
    for decorator in decorators.field_serializers.values():
        custom.update(decorator.info.fields)
    return None if "*" in custom else custom


@dataclasses.dataclass(frozen=True)
class _FieldShape:
    annotation: object
    metadata: tuple[object, ...]
    alias: str | None


def _field_shapes(cls: type) -> dict[str, _FieldShape] | None:
    """Annotation, ``Annotated`` metadata and alias of each field of *cls*.

    ``None`` when a stdlib dataclass's type hints cannot be resolved.
    """
    field_infos: dict[str, FieldInfo] | None = getattr(cls, "__pydantic_fields__", None)
    if field_infos is not None:
        return {
            name: _FieldShape(
                info.annotation,
                tuple(info.metadata),
                info.serialization_alias or info.alias,
            )
            for name, info in field_infos.items()
        }
    # A stdlib dataclass: pydantic serializes it from its type hints.
    try:
        hints = typing.get_type_hints(cls, include_extras=True)
    except Exception:  # noqa: BLE001 — unresolvable hints: restore nothing
        return None
    return {
        f.name: _FieldShape(hints[f.name], (), None)
        for f in dataclasses.fields(cls)
        if f.name in hints
    }


def _plain_fields(cls: type) -> dict[str, str] | None:
    """Map each wire key of *cls* to the field whose value pydantic writes as-is.

    Only fields whose value goes through pydantic's own serializers are
    listed: a field with a ``field_serializer``, a ``PlainSerializer`` or a
    ``WrapSerializer`` decides its own output, including an intentional
    ``null``, so it is left out. ``None`` when the class has a
    ``model_serializer`` (the whole output is the user's) or its fields
    cannot be resolved.
    """
    custom = _custom_serialized_fields(cls)
    shapes = _field_shapes(cls)
    if custom is None or shapes is None:
        return None
    keys: dict[str, str] = {
        name: name
        for name, shape in shapes.items()
        if name not in custom
        and not _annotation_has_serializer(shape.annotation)
        and not any(map(_is_serializer, shape.metadata))
    }
    # A by-alias dump writes the alias; add it unless it names another field.
    for name in list(keys):
        alias = shapes[name].alias
        if alias and alias not in shapes:
            keys[alias] = name
    return keys


def _restore_fields(obj: object, wire: dict[str, object]) -> dict[str, object]:
    """Restore nulled floats in the plain fields of a model or dataclass."""
    keys = _plain_fields(type(obj))
    if keys is None:
        return wire
    extra = getattr(obj, "__pydantic_extra__", None) or {}
    restored: dict[str, object] = {}
    for key, wire_value in wire.items():
        if key in keys:
            restored[key] = _restore_non_finite(getattr(obj, keys[key]), wire_value)
        elif key in extra:
            restored[key] = _restore_non_finite(extra[key], wire_value)
        else:
            # A computed field, or a key this walk cannot place.
            restored[key] = wire_value
    return restored


def _restore_non_finite(value: object, wire: object) -> object:
    """Put back the non-finite floats that pydantic wrote as ``null``.

    Walks the original *value* beside *wire*, the parsed JSON pydantic wrote
    for it. A ``null`` on the wire where *value* holds a non-finite float
    becomes that float again, but only where pydantic's own float serializer
    wrote it: a field with its own serializer, or a subtree whose shape does
    not match, is left as the wire has it.
    """
    if wire is None:
        if isinstance(value, float) and not math.isfinite(value):
            return value
        return None
    if isinstance(value, RootModel):
        # Serialized as its root value; only a plain ``root`` is walked.
        keys = _plain_fields(type(value))
        return _restore_non_finite(value.root, wire) if keys else wire
    if isinstance(value, BaseModel) or (
        dataclasses.is_dataclass(value) and not isinstance(value, type)
    ):
        return _restore_fields(value, wire) if isinstance(wire, dict) else wire
    if isinstance(wire, dict) and isinstance(value, dict):
        if len(wire) != len(value):
            return wire
        # Paired by position: the wire keeps the dict's order, and a
        # non-string key (int, enum) is written as a string.
        return {
            key: _restore_non_finite(item, wire_item)
            for (key, wire_item), item in zip(wire.items(), value.values(), strict=True)
        }
    if isinstance(wire, list) and isinstance(value, (list, tuple, set, frozenset)):
        if len(wire) != len(value):
            return wire
        # A set is written in its iteration order, which ``list()`` repeats.
        return [
            _restore_non_finite(item, w)
            for item, w in zip(list(value), wire, strict=True)
        ]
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
        if (
            payload is None
            or b"null" not in payload.data
            or not _holds_non_finite(value)
        ):
            return payload
        wire = from_json(payload.data, allow_inf_nan=True)
        restored = _restore_non_finite(value, wire)
        if restored == wire:
            # Nothing was nulled (NaN never compares equal, so any restored
            # NaN makes the trees differ): keep the parent's exact bytes.
            return payload
        payload.data = to_json(restored, inf_nan_mode="constants")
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
