"""One serialisation seam for asset-mapper return values (FND-2056).

Every connector on the v3 asset-mapper pattern hands the SDK whatever its
``map_<entity>()`` returned and expects a JSONL line in the Atlas wire shape
back. Before this module each template did that inline, by probing method
names and falling back to writing the *raw source record* when none matched —
which published unmapped rows as entities and still reported SUCCESS. A
``pyatlan_v9`` asset hit that fallback, because its serialiser is
``to_nested_bytes()`` and it has none of the probed names.

The dispatch here is ordered and closed: the cheapest native encoder wins, and
an unrecognised type raises :class:`~application_sdk.common.errors.UnserializableMapperResultError`
rather than silently degrading. Each accepted shape is declared as a
``runtime_checkable`` Protocol so the contract is a named type rather than a
string method name spelled out at the call site.

The seam also owns **framework-injected attributes** — values the SDK holds
that the mapper is never handed, so an asset-returning mapper cannot set them
correctly on its own. Today that is ``connectionName`` (FND-2056), the
three ``lastSync*`` attributes (FND-2097), and a default top-level
``status: ACTIVE`` (FND-3928) — the one value Atlas needs to restore a
soft-deleted entity on upsert. All are injected here rather than copied into
every connector, because a copy in every connector is how they ended up wrong
or missing in the first place. It also owns the one
framework-*removed* value: the placeholder ``guid`` pyatlan creators put on
every asset (FND-2720), for the same reason.

What this module does **not** decide is the *envelope* — the shape of the line
once serialisation has happened, and in particular where relationship
references live. That is
:mod:`application_sdk.common.entity_envelope` (FND-2137), which
:func:`entity_bytes` applies through its ``envelope`` and ``decorations``
arguments. Dispatch here, envelope there: this module answers "how do I
serialise this object at all", that one answers "what does the finished line
look like", and keeping them apart is what stops either becoming the place
every new connector-specific knob gets bolted on.

Public API::

    from application_sdk.common.asset_serialization import entity_bytes
    from application_sdk.common.last_sync import resolve_last_sync_details

    # Resolve ONCE per transform activity, never per record: every asset a run
    # produces should carry the same lastSyncRunAt.
    last_sync = resolve_last_sync_details()

    line = entity_bytes(
        asset,
        connection_name="my-conn",
        last_sync=last_sync,
        entity_type="table",
    )

Non-SQL apps get the same behaviour from the same call — this module is the
shared seam, and nothing in it is SQL-specific. ``SqlApp.transform_entity``
is simply its first caller.
"""

from __future__ import annotations

import dataclasses
import math
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, ClassVar, Protocol, runtime_checkable

import msgspec
from typing_extensions import deprecated

from application_sdk.clients.sql_typecasters import _tolerant_utf8_decode
from application_sdk.common.entity_envelope import (
    DEFAULT_ENVELOPE,
    EntityDecorations,
    EntityEnvelopePolicy,
    EnvelopeShape,
    apply_envelope,
    to_atlas_format_dict,
)
from application_sdk.common.errors import UnserializableMapperResultError
from application_sdk.common.last_sync import (
    LastSyncDetails,
    LastSyncStampable,
    set_last_sync_details_on_asset,
)
from application_sdk.errors.leaves import InternalError

__all__ = [
    "NestedBytesAsset",
    "NestedDictAsset",
    "ModelDumpAsset",
    "UnserializableValue",
    "entity_bytes",
    "orjson_default",
    "raw_record_bytes",
]


@runtime_checkable
class NestedBytesAsset(Protocol):
    """An asset that encodes itself straight to Atlas nested-format JSON bytes.

    ``pyatlan_v9`` assets implement this (msgspec-backed, no dict
    intermediate). It is first in the dispatch because it is the only shape
    that needs no JSON pass at all on the SDK side.
    """

    def to_nested_bytes(self) -> bytes: ...


@runtime_checkable
class NestedDictAsset(Protocol):
    """An asset that renders itself as an Atlas nested-format ``dict``."""

    def to_nested_dict(self) -> dict[str, Any]: ...


@runtime_checkable
class ModelDumpAsset(Protocol):
    """A pydantic-style model exposing ``model_dump()``.

    Kept for the pyatlan v1 assets some connectors still build. It is last of
    the object shapes deliberately: ``model_dump()`` yields the model's own
    field names, which for a snake_case pydantic asset is *not* the Atlas wire
    shape. An asset that also exposes one of the nested encoders above is
    therefore serialised through that instead.
    """

    def model_dump(self) -> dict[str, Any]: ...


@dataclass(kw_only=True)
class UnserializableValue(InternalError, TypeError):
    """A nested value ``_json_enc_hook`` cannot render, naming its type.

    Keep TypeError compatibility and report only the offending type.
    """

    code: ClassVar[str] = "INTERNAL_UNSERIALIZABLE_VALUE"
    type_name: str = ""

    # Intentional: dataclass fields define the wire-evidence schema; custom __init__ keeps the positional type_name signature callers use.
    def __init__(self, type_name: str) -> None:
        InternalError.__init__(
            self, message=f"Object of type {type_name} is not JSON-serializable"
        )
        self.type_name = type_name


@deprecated(
    "orjson_default is deprecated. Use raw_record_bytes for SQL rows: passing a "
    "hook to msgspec does not convert Decimal or bytes, which msgspec encodes "
    "natively. Will be removed in v3.68.0."
)
def orjson_default(obj: Any) -> Any:
    """Keep the legacy encoder's Fragment contract until consumers migrate."""
    return _legacy_json_default(obj)


def _legacy_json_default(obj: object) -> object:
    """Adapt raw numeric fragments for callers still using the legacy encoder."""
    value = _json_enc_hook(obj)
    if isinstance(value, msgspec.Raw):
        # Imported here, not at module level: only a caller still on orjson
        # reaches this branch, and orjson leaves the SDK in FND-6484.
        # conformance: ignore[O008] FND-6484 compat shim for callers still on orjson
        import orjson  # noqa: PLC0415 - only callers still on orjson reach this

        # conformance: ignore[O007] FND-6484 orjson default= hooks must return a Fragment
        return orjson.Fragment(bytes(memoryview(value)))
    return value


def _json_enc_hook(obj: object) -> object:
    """Prepare SQL values for JSON: the SDK's msgspec ``enc_hook``.

    Private on purpose. msgspec encodes ``Decimal`` and ``bytes`` natively and
    never calls an ``enc_hook`` for them, so this function only has effect where
    a value is passed to it explicitly, as :func:`raw_record_bytes` does. Code
    outside this module should call :func:`raw_record_bytes`.

    msgspec handles decimals and bytes natively as strings and base64.
    Apply our wire conventions before encoding so the hook is not bypassed.

    ``Decimal`` keeps its exact value:

    - A value whose shortest ``float`` text reads back as the same number
      (``1.5``, ``0.1``, ``42``) is returned as that ``float``, so its bytes
      are what they always were.
    - A finite value a ``float`` would change (an integer past 2**53, a
      fraction with more than 17 significant digits) is written as a JSON
      number with the ``Decimal``'s own digits. msgspec reads an integer of
      that kind back as the exact ``int``. A fraction it reads back as the
      nearest ``float``, so a reader that decodes with plain ``msgspec.json.decode``
      (``SqlApp``'s transform, which hands the row to ``map_<entity>``) sees
      the same rounded ``float`` it saw before; the exact digits stay in the
      file for a reader that parses numbers as ``Decimal``.
    - ``NaN``, ``sNaN``, ``Infinity`` and ``-Infinity`` have no JSON number,
      and a value beyond the ``float`` range is one no JSON reader the SDK
      uses can parse as a number, so these are written as their ``str()``
      text (``"NaN"``, ``"Infinity"``, ``"1E+400"``) — never ``null``, which is
      what SQL NULL looks like.

    A native ``float`` never reaches this function: msgspec writes it itself,
    and writes ``NaN`` and ``±Infinity`` as ``null``. A raw-JSONL writer must
    therefore use :func:`raw_record_bytes`, which applies the same text rule
    to non-finite floats before msgspec sees them.

    ``bytes`` decode as UTF-8 through the same tolerant decoder the SQL
    clients use (:mod:`application_sdk.clients.sql_typecasters`): a byte that
    is not valid UTF-8 becomes ``U+FFFD`` and emits that module's rate-limited
    WARNING, so the loss is visible in the logs rather than only in the data.

    Raises:
        UnserializableValue: *obj* is none of those — a ``TypeError`` subclass,
            so the msgspec protocol is honoured and the type name survives for
            :func:`entity_bytes` to attribute.
    """
    if isinstance(obj, Decimal):
        return _decimal_to_json(obj)
    if isinstance(obj, (bytes, bytearray)):
        return _tolerant_utf8_decode(obj)[0]
    # A TypeError as well as an AppError: callers rely on both.
    raise UnserializableValue(type(obj).__name__)


def raw_record_bytes(record: dict[str, Any]) -> bytes:
    """Encode one source record as a raw-JSONL line, newline included.

    The shared encoder for every raw-JSONL writer (``SqlApp``'s extract is the
    first). Non-JSON types go through :func:`_json_enc_hook`. Non-finite
    floats are rewritten first, because msgspec encodes a native ``float``
    itself and writes ``NaN``, ``Infinity`` and ``-Infinity`` as ``null`` —
    the same bytes as SQL NULL. Drivers return them as ``float`` for DOUBLE,
    FLOAT and REAL columns, so they are written as the text a non-finite
    ``Decimal`` gets (``"NaN"``, ``"Infinity"``, ``"-Infinity"``), inside
    nested lists, tuples, dicts and dataclass instances too — every container
    msgspec encodes natively.

    *record* is a ``dict`` rather than any ``Mapping`` because that is what
    msgspec encodes: a ``MappingProxyType`` or other non-``dict`` mapping is
    not JSON to it and would raise.

    Flat JSON-native rows go straight to the encoder. Normalization never
    mutates the input.

    Raises:
        UnserializableValue: a value is a type neither msgspec nor
            :func:`_json_enc_hook` can render.
    """
    if all(type(key) is str and _plain_value(value) for key, value in record.items()):
        return _asset_encoder.encode(record) + b"\n"
    return _asset_encoder.encode(_prepare_json(record, raw=True)) + b"\n"


_PLAIN_TYPES = frozenset((str, bool, type(None)))
_asset_encoder = msgspec.json.Encoder(enc_hook=_json_enc_hook)


def _plain_value(value: object) -> bool:
    """Values the encoder can write directly without changing SQL wire bytes."""
    if type(value) is int:
        return -(2**63) <= value < 2**64
    if type(value) is float:
        return abs(value) < 1e16
    return type(value) in _PLAIN_TYPES


def _dataclass_fields(value: object) -> tuple[dataclasses.Field[Any], ...]:
    """The fields msgspec writes for *value*: none unless it is a dataclass instance."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.fields(value)
    return ()


def _prepare_float(value: float, *, raw: bool) -> object:
    """Keep the exponent sign for large numbers and SQL text for non-finite values."""
    if math.isfinite(value):
        if abs(value) >= 1e16:
            return msgspec.Raw(float.__repr__(value).encode("ascii"))
        return value
    if not raw:
        return None
    if math.isnan(value):
        return "NaN"
    return "Infinity" if value > 0 else "-Infinity"


def _prepare_json(value: object, *, raw: bool) -> object:
    """Preserve SQL wire types that bypass msgspec's enc_hook."""
    if _plain_value(value):
        return value
    # A plain integer would have returned above. Reject wider integers and
    # other types msgspec would silently accept beyond the previous contract.
    if type(value) is int or isinstance(value, (set, frozenset, msgspec.Raw)):
        raise UnserializableValue(type(value).__name__)
    if isinstance(value, float):
        return _prepare_float(value, raw=raw)
    if isinstance(value, (Decimal, bytes, bytearray)):
        return _json_enc_hook(value)
    if type(value) is datetime:
        return value.isoformat()
    if isinstance(value, dict):
        if any(not isinstance(k, str) for k in value):
            raise UnserializableValue("non-string dictionary key")
        return {k: _prepare_json(v, raw=raw) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_prepare_json(v, raw=raw) for v in value]
    if fields := _dataclass_fields(value):
        return {
            f.name: _prepare_json(getattr(value, f.name), raw=raw)
            for f in fields
            if not f.name.startswith("_")
        }
    return value


def _decimal_to_json(value: Decimal) -> float | str | msgspec.Raw:
    """Render *value* for :func:`_json_enc_hook` without changing what it says.

    See :func:`_json_enc_hook` for the three cases. The ``float`` case is
    checked by reading msgspec's own output for the ``float`` (its shortest
    round-trip text, which ``repr`` matches) back as a ``Decimal``: equal means
    the bytes written already state the exact value.
    """
    if not value.is_finite():
        return str(value)
    as_float = float(value)
    if as_float in (float("inf"), float("-inf")):
        # Finite as a Decimal, but past the float range: msgspec.json.decode rejects
        # such a number outright, which would make the whole JSONL line
        # unreadable.
        return str(value)
    if Decimal(repr(as_float)) == value:
        # Written as a native float of that size is (see _prepare_float), so a
        # large value keeps orjson's exponent text: ``1e+22``, not ``1e22``.
        if abs(as_float) >= 1e16:
            return msgspec.Raw(float.__repr__(as_float).encode("ascii"))
        return as_float
    # str() of a finite Decimal is always a valid JSON number ("1E+2",
    # "0E-7", "-0.1"), so the fragment cannot corrupt the document.
    #
    # The exact digits are for the file, not for every reader of it: SqlApp's
    # transform decodes with msgspec.json.decode, which yields the exact int for an
    # integer but the nearest float for a fraction, as before this change.
    # Decoding numbers as Decimal there instead would hand every mapper a
    # Decimal where it gets a float today, and ``Decimal * float`` raises
    # TypeError, so mappers keep the float and the file keeps the digits.
    return msgspec.Raw(str(value))


def _set_connection_name(asset: object, connection_name: str) -> None:
    """Stamp ``connectionName`` onto *asset* when the mapper left it unset.

    The SDK holds the connection name; the mapper is handed only the connection
    *qualified name*, so without this an asset-returning mapper loses the
    attribute entirely. Done before the dispatch rather than by patching a
    serialised dict afterwards — the value belongs on the asset, and one of the
    supported shapes (``to_nested_bytes``) never produces a dict to patch.

    An existing value always wins: a mapper that set it deliberately is the
    authority.
    """
    if isinstance(asset, dict):
        attributes = asset.setdefault("attributes", {})
        if isinstance(attributes, dict):
            attributes.setdefault("connectionName", connection_name)
        return

    # Anything else: only touch an attribute the object actually declares, and
    # only when it is empty. ``pyatlan_v9`` leaves it as msgspec ``UNSET``,
    # pydantic models as ``None`` — both falsy, so one truthiness test covers
    # every shape without importing either library.
    try:
        current = getattr(asset, "connection_name")
    except Exception:  # noqa: BLE001 - a property that raises is not ours to fix
        return
    if current:
        return
    try:
        asset.connection_name = connection_name  # pyright: ignore[reportAttributeAccessIssue]
    except (AttributeError, TypeError):
        # Frozen or slot-less asset: the attribute is simply not settable.
        # Losing connectionName is worse than failing the run only if the
        # asset genuinely needs it, and every asset type that does exposes a
        # settable field. Swallow rather than fail the whole transform.
        return


#: The Atlas entity status a mapper that says nothing is taken to mean. The
#: wire value of pyatlan's ``EntityStatus.ACTIVE``, spelled as a plain string
#: so this module stays free of a pyatlan import: a ``pyatlan_v9`` asset types
#: the field as ``str``, and a dict mapper writes JSON values.
_DEFAULT_STATUS = "ACTIVE"


def _set_default_status(asset: object) -> None:
    """Default the entity's top-level ``status`` to ``ACTIVE`` when unset.

    Atlas restores a soft-deleted entity on upsert only when the payload
    carries ``status: ACTIVE`` at the entity root. Without it, an entity a
    narrower crawl soft-deleted is updated in place when it reappears but
    stays DELETED — and nothing reports it. The legacy Atlas transformer
    always set it; a mapper building pyatlan assets has to remember to, and
    the ones that forgot are how this kept recurring.

    Set on the asset before the dispatch, for the same reason as
    ``connectionName``: ``to_nested_bytes`` never produces a dict to patch.

    An existing value always wins — a mapper that emits ``DELETED`` is
    deliberately retiring the entity.
    """
    if isinstance(asset, dict):
        # Root key, not under ``attributes``: that is where Atlas reads it.
        # ``setdefault``, so an explicit null is left as the mapper wrote it.
        asset.setdefault("status", _DEFAULT_STATUS)
        return

    # ``pyatlan_v9`` leaves an unset status as msgspec ``UNSET``, a pydantic
    # model as ``None`` — both falsy, the same single test
    # ``_set_connection_name`` relies on.
    try:
        current = getattr(asset, "status")
    except Exception:  # noqa: BLE001 - a property that raises is not ours to fix
        return
    if current:
        return
    try:
        asset.status = _DEFAULT_STATUS  # pyright: ignore[reportAttributeAccessIssue]
    except (AttributeError, TypeError, ValueError):
        # Frozen asset: same trade-off as connectionName — skip the default
        # rather than fail the whole transform. ``ValueError`` because a
        # frozen pydantic model refuses with ``ValidationError``, which
        # subclasses it; caught by base so this module needs no pydantic.
        return


#: pyatlan's ``@init_guid`` placeholder: ``str(-int(random() * 1e16))``. That
#: is a negative integer, or ``"0"`` on the vanishingly rare draw that
#: truncates to zero. A real Atlas guid is a UUID and can never match.
_PLACEHOLDER_GUID = re.compile(r"-[0-9]+|0")


def _is_placeholder_guid(value: object) -> bool:
    return isinstance(value, str) and _PLACEHOLDER_GUID.fullmatch(value) is not None


def _clear_placeholder_guid(asset: object) -> None:
    """Drop the random placeholder ``guid`` a pyatlan creator put on *asset*.

    pyatlan's ``.creator()`` methods are wrapped in ``@init_guid``, which sets
    ``guid`` to a fresh random negative integer on every call. It means "not
    yet persisted" to pyatlan's own client, which resolves it on save — but
    the SDK never saves. It writes the value into the transformed output,
    where it is noise that changes on every run: ``atlan-publish-app`` hashes
    the whole entity, so every entity lands as DIFF rather than SYNCED and
    pays for a full per-entity diff that then finds nothing.

    Cleared on the asset, before the dispatch, for the same reason
    ``connectionName`` is set there: ``to_nested_bytes`` never produces a dict
    to patch, and doing it once here covers every envelope path with no extra
    JSON pass. A real guid — a mapper that deliberately addresses an existing
    entity — is left exactly as it is.
    """
    if isinstance(asset, dict):
        if _is_placeholder_guid(asset.get("guid")):
            del asset["guid"]
        return

    try:
        current = getattr(asset, "guid")
    except Exception:  # noqa: BLE001 - a property that raises is not ours to fix
        return
    if not _is_placeholder_guid(current):
        return

    # ``pyatlan_v9`` assets are msgspec structs, where "absent" is ``UNSET``
    # and ``None`` would encode as an explicit null. Anything else (a pyatlan
    # v1 pydantic model) has ``None`` as its absent value.
    cleared = msgspec.UNSET if isinstance(asset, msgspec.Struct) else None
    try:
        asset.guid = cleared  # pyright: ignore[reportAttributeAccessIssue]
    except (AttributeError, TypeError):
        # Frozen asset: the placeholder costs a redundant diff, not a wrong
        # entity. Same trade-off as connectionName.
        return


#: The dict path's ``(resolved field, Atlas wire key)`` table for the two
#: *conditional* values only. ``run_at_ms`` is deliberately absent: the
#: primitive assigns it unconditionally, so folding it into a uniform
#: truthiness loop here made the dict path drop ``run_at_ms=0`` while the
#: object path kept it. The asymmetry is real, so it is spelled out rather
#: than hidden in a table.
#:
#: The object path needs no table at all — it goes through the primitive,
#: which knows its own field names.
_LAST_SYNC_OPTIONAL_KEYS: tuple[tuple[str, str], ...] = (
    ("run", "lastSyncRun"),
    ("workflow_name", "lastSyncWorkflowName"),
)


def _set_last_sync(asset: object, details: LastSyncDetails) -> None:
    """Stamp ``lastSyncRun`` / ``lastSyncWorkflowName`` / ``lastSyncRunAt``.

    These identify *which* run last touched the asset. They are run identity,
    not asset content: the mapper is handed a record and a connection
    qualified name, so it cannot resolve the AE-dispatched workflow id or the
    end-to-end correlation id — a connector that tries reaches for
    ``input.workflow_id`` and stamps the *child* workflow's Temporal id, which
    is not clickable back to the AE run.

    So, unlike ``connectionName``, a value already on the asset does **not**
    win: whoever resolved *details* had the run context the mapper did not.

    Which of the three that applies to is the primitive's rule, and both
    paths below honour it exactly: an empty resolved ``run`` /
    ``workflow_name`` is never written, so outside Temporal a hand-set value
    survives rather than being blanked — while ``run_at_ms`` is *always*
    written, including a caller's explicit ``0``. ``LastSyncDetails``
    documents ``run_at_ms`` as an accepted override, so 0 is a value a caller
    can mean, not an absence.

    The object path is :func:`set_last_sync_details_on_asset`, unwrapped: the
    SDK has one implementation of "what stamping means" and this is not a
    second one. All this function adds is the aperture ``entity_bytes``
    already has and the primitive does not — it takes ``object``, so the
    shape may be a dict, or may not declare the fields, or may refuse
    assignment.
    """
    if isinstance(asset, dict):
        # The one case the primitive deliberately cannot serve. BLDX-1229
        # removed its dict-shaped helpers to stop *new* code adopting
        # dict transformation, and that stands: nothing public is added
        # back here. But ``entity_bytes`` has always accepted a dict in the
        # Atlas wire shape, and ``SqlApp.map_<entity>`` is annotated to
        # return one — so stamping every shape except that one would leave
        # exactly the silent per-shape gap this change exists to close.
        attributes = asset.setdefault("attributes", {})
        if not isinstance(attributes, dict):
            return
        for field, wire_key in _LAST_SYNC_OPTIONAL_KEYS:
            value = getattr(details, field)
            if value:
                attributes[wire_key] = value
        attributes["lastSyncRunAt"] = details.run_at_ms
        return

    if not isinstance(asset, LastSyncStampable):
        # A shape declaring none of the three. Its own serialiser would
        # ignore an invented field, and the SDK does not add fields to
        # somebody else's model.
        return

    try:
        set_last_sync_details_on_asset(asset, details=details)
    except (AttributeError, TypeError):
        # Frozen or read-only asset. Same trade-off as connectionName:
        # losing a debugging attribute beats failing the whole transform.
        return


def _where(entity_type: str | None) -> str:
    """The `` while transforming <entity>`` clause, or nothing when unknown."""
    return f" while transforming {entity_type}" if entity_type else ""


def _dumps(payload: Any, asset: object, entity_type: str | None) -> bytes:
    """``msgspec.json.encode`` with this module's typed error on an unrenderable value.

    A dict the mapper produced can still hold a value msgspec cannot render —
    a driver type that is neither ``Decimal`` nor ``bytes``. Left unwrapped
    that surfaces as a bare ``TypeError``, which fails the activity loudly but
    lands outside the ``DataIntegrityError`` / ``APP_OWNER`` attribution the
    rest of this seam guarantees, so the Automation Engine cannot read who owns
    it from the typed fields.
    """
    try:
        return _asset_encoder.encode(_prepare_json(payload, raw=False))
    except (TypeError, RecursionError, msgspec.EncodeError) as exc:
        if isinstance(exc, UnserializableValue):
            raise UnserializableMapperResultError(
                message=(
                    f"Asset mapper result{_where(entity_type)} holds a "
                    f"{exc.type_name} value, which the SDK cannot serialise "
                    f"to the Atlas wire shape"
                ),
                observed=exc.type_name,
                location=entity_type,
            ) from exc
        # The encoder's own text is deliberately not interpolated into
        # ``message`` (E015: it breaks dashboard grouping and can carry
        # unsanitised payload text). ``from exc`` keeps it on the traceback.
        raise UnserializableMapperResultError(
            message=(
                f"Asset mapper result{_where(entity_type)} could not be encoded as JSON"
            ),
            observed=type(asset).__name__,
            location=entity_type,
        ) from exc


def _checked_line(line: bytes, asset: object, entity_type: str | None) -> bytes:
    """Reject a ``to_nested_bytes()`` result that is not a single JSON line.

    The caller writes this verbatim and appends one ``b"\\n"``, so bytes that
    already span lines would split one entity across several JSONL records —
    well-formed lines, wrong count, no error. That is the same silent,
    count-passing damage this module exists to remove, so it is refused here
    rather than trusted. ``pyatlan_v9``'s encoder is compact, but
    ``NestedBytesAsset`` is public: any implementer can reach this branch.
    """
    if b"\n" in line or b"\r" in line:
        observed = type(asset).__name__
        raise UnserializableMapperResultError(
            message=(
                f"{observed}.to_nested_bytes(){_where(entity_type)} returned "
                f"JSON spanning more than one line; the Atlas wire format is "
                f"one entity per JSONL record"
            ),
            observed=observed,
            location=entity_type,
        )
    return line


# An integer outside msgspec's 64-bit range has at least 20 digits, or 19 after a
# minus sign. Checking the bytes first keeps the common case (no such run) free of
# a second walk.
_WIDE_INT_DIGITS = re.compile(rb"\d{20,}|-\d{19}")
_INT_RANGE = (-(2**63), 2**64)


def _wide_ints_as_floats(value: dict[str, Any], line: bytes) -> dict[str, Any]:
    """Turn integers outside the 64-bit range back into the floats orjson gave.

    ``orjson.loads`` read such an integer as the nearest ``float``; msgspec
    reads it exactly, and the flattened entity path then rejects the wide
    ``int`` as unserializable. Converting here keeps a ``to_nested_bytes``
    asset that carried one emitting what it emitted before.
    """
    if not _WIDE_INT_DIGITS.search(line):
        return value
    return {k: _floats_for_wide_ints(v) for k, v in value.items()}


def _floats_for_wide_ints(value: object) -> object:
    if type(value) is int and not _INT_RANGE[0] <= value < _INT_RANGE[1]:
        return float(value)
    if isinstance(value, dict):
        return {k: _floats_for_wide_ints(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_floats_for_wide_ints(v) for v in value]
    return value


def _nested_dict(asset: object, entity_type: str | None) -> dict[str, Any]:
    """The nested-format dict for *asset*, by the same ordered dispatch.

    Split out of :func:`entity_bytes` because the envelope path needs a dict
    where the identity path can stay on raw bytes. The order is the dispatch
    order and must not drift from it: a shape that serialises one way as bytes
    and another way as a dict is the per-shape gap this module exists to close.

    Raises:
        UnserializableMapperResultError: *asset* is none of the supported
            shapes.
    """
    if isinstance(asset, NestedBytesAsset):
        line = _checked_line(asset.to_nested_bytes(), asset, entity_type)
        return _wide_ints_as_floats(msgspec.json.decode(line), line)
    if isinstance(asset, NestedDictAsset):
        return asset.to_nested_dict()
    if isinstance(asset, ModelDumpAsset):
        return asset.model_dump()
    if isinstance(asset, dict):
        return asset

    observed = type(asset).__name__
    raise UnserializableMapperResultError(
        message=(
            f"Asset mapper returned {observed}{_where(entity_type)}, which the "
            f"SDK cannot serialise to the Atlas wire shape"
        ),
        observed=observed,
        location=entity_type,
    )


def entity_bytes(
    asset: object,
    *,
    connection_name: str = "",
    last_sync: LastSyncDetails | None = None,
    entity_type: str | None = None,
    envelope: EntityEnvelopePolicy | None = None,
    decorations: EntityDecorations | None = None,
) -> bytes:
    """Serialise a mapper's return value to one Atlas wire-shape JSON line.

    A placeholder ``guid`` from a pyatlan creator (a negative-integer string)
    is removed on every path; a real guid is kept. A top-level ``status`` the
    mapper left unset is defaulted to ``ACTIVE``; an explicit one is kept.

    Args:
        asset: Whatever ``map_<entity>()`` returned — a ``pyatlan_v9`` asset, a
            pyatlan v1 asset, any object matching one of the protocols in this
            module, or a plain ``dict`` already in the Atlas wire shape.
        connection_name: Connection display name to stamp on the asset when the
            mapper left it unset. Empty string skips the injection.
        last_sync: Run-identity values to stamp, from
            :func:`application_sdk.common.last_sync.resolve_last_sync_details`.
            Resolve it **once per transform activity** and pass the same
            object for every record, so one crawl produces one
            ``lastSyncRunAt``. ``None`` (the default) skips the injection —
            for a caller that has already stamped the asset itself, or one
            running outside any run context.
        entity_type: Entity being transformed (``"table"``, ``"column"``, …).
            Carried into the error so a failure names where it happened.
        envelope: The connector's declared
            :class:`~application_sdk.common.entity_envelope.EntityEnvelopePolicy`.
            ``None`` (the default) means
            :data:`~application_sdk.common.entity_envelope.DEFAULT_ENVELOPE` —
            **flattened**, which is a change from the pre-FND-2137 output. A
            caller that must keep the pyatlan-native shape pins
            ``EnvelopeShape.PYATLAN`` rather than relying on the default.
        decorations: Top-level contract fields to add to the entity root, as an
            :class:`~application_sdk.common.entity_envelope.EntityDecorations`.
            ``None`` adds none.

    Returns:
        Compact JSON bytes with no trailing newline. JSON string escaping means
        the result never contains a raw newline, so the caller can write it as
        a JSONL record directly.

    Raises:
        UnserializableMapperResultError: *asset* is none of the supported
            shapes — the branch that used to write the unmapped raw source
            record and report success; a supported shape holds a nested value
            that cannot be rendered; or ``to_nested_bytes()`` returned bytes
            spanning more than one line.
    """
    _clear_placeholder_guid(asset)
    _set_default_status(asset)
    if connection_name:
        _set_connection_name(asset, connection_name)
    if last_sync is not None:
        _set_last_sync(asset, last_sync)

    policy = envelope if envelope is not None else DEFAULT_ENVELOPE

    if policy.is_identity and decorations is None:
        # The pre-FND-2137 path, byte for byte. Reached only by a caller that
        # pinned PYATLAN: the migration lever is worth nothing if it produces
        # output merely equivalent to what it is standing in for.
        if isinstance(asset, NestedBytesAsset):
            return _checked_line(asset.to_nested_bytes(), asset, entity_type)
        return _dumps(_nested_dict(asset, entity_type), asset, entity_type)

    entity = None
    already_flattened = False
    if policy.shape is EnvelopeShape.FLATTENED:
        # pyatlan owns its own flattening, and its encoder is cheaper than the
        # nested one plus our pass. ``None`` means "not a pyatlan_v9 asset" —
        # a dict or a v1 model — which the generic path below handles.
        entity = to_atlas_format_dict(asset)
        already_flattened = entity is not None
    if entity is None:
        entity = _nested_dict(asset, entity_type)

    entity = apply_envelope(
        entity,
        policy=policy,
        decorations=decorations,
        already_flattened=already_flattened,
    )
    return _dumps(entity, asset, entity_type)
