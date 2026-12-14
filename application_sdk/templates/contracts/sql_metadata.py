"""Typed contracts for SQL metadata extraction.

These replace the ``Dict[str, Any]`` interfaces used by
``BaseSQLMetadataExtractionWorkflow`` and ``BaseSQLMetadataExtractionActivities``.
"""

from __future__ import annotations

import math
from typing import Annotated, Any, ClassVar, get_args

import orjson
from pydantic import (
    BeforeValidator,
    Field,
    JsonValue,
    StrictBool,
    StrictFloat,
    StrictInt,
    ValidationInfo,
    field_validator,
    model_validator,
)
from typing_extensions import TypeAliasType

from application_sdk._logging import get_logger
from application_sdk.common.sql_filters import (
    SAFE_FILTER_PATTERN,
    normalize_legacy_filter_value,
    validate_filter_no_sql_injection,
    validate_filter_regex_syntax,
)
from application_sdk.contracts.base import (
    Input,
    Output,
    OutputStatus,
    PublishInputMixin,
)
from application_sdk.contracts.types import (
    AssetArtifact,
    ConnectionRef,
    FileReference,
    MaxItems,
    TreeSelection,
)
from application_sdk.credentials.ingress import (
    declared_agent_spec_type,
    normalize_agent_json,
)
from application_sdk.credentials.ref import CredentialRef
from application_sdk.credentials.spec import AgentCredentialSpec
from application_sdk.errors.wire import FailureDetails

__all__ = [
    "ExtractionInput",
    "ExtractionOutput",
    "ExtractionTaskInput",
    "ExtractionTaskOutput",
    "FetchColumnsInput",
    "FetchColumnsOutput",
    "FetchDatabasesInput",
    "FetchDatabasesOutput",
    "FetchProceduresInput",
    "FetchProceduresOutput",
    "FetchSchemasInput",
    "FetchSchemasOutput",
    "FetchTablesInput",
    "FetchTablesOutput",
    "FetchViewsInput",
    "FetchViewsOutput",
    "FILTER_TREE_MAX_CHILDREN",
    "FILTER_TREE_MAX_DEPTH",
    "FILTER_TREE_MAX_LIST_ITEMS",
    "FILTER_TREE_MAX_NODES",
    "FILTER_TREE_MAX_STRING_LENGTH",
    "FILTER_TREE_MAX_TOTAL_CHARS",
    "FilterMap",
    "FilterTree",
    "OPAQUE_JSON_MAX_CHILDREN",
    "OPAQUE_JSON_MAX_DEPTH",
    "OPAQUE_JSON_MAX_INT",
    "OPAQUE_JSON_MAX_LIST_ITEMS",
    "OPAQUE_JSON_MAX_NODES",
    "OPAQUE_JSON_MAX_STRING_LENGTH",
    "OPAQUE_JSON_MAX_TOTAL_CHARS",
    "OPAQUE_JSON_MIN_INT",
    "OpaqueJson",
    "PrimeAuthOutput",
    "TransformInput",
    "TransformOutput",
    "TreeSelectionExtractionInput",
]


_logger = get_logger(__name__)

# Type alias for SQL filter maps: database-regex → list of schema-regexes.
# Example: {"^prod$": ["^analytics$", "^reporting$"]}
# Bounded: 100 databases × 1000 schemas-per-database — well above any
# realistic source while still keeping payload-size guarantees.
FilterMap = Annotated[
    dict[str, Annotated[list[str], MaxItems(1000)]],
    MaxItems(100),
]

# ---------------------------------------------------------------------------
# FilterTree: a bounded legacy filter tree (FND-6212).
#
# Legacy filter configs are trees whose values can be a nested object, a list
# of strings, a string ("*" or ""), a boolean or null, at any level:
#     {"^cat$": "*", "^db$": ["^s1$"], "^lake$": {"^s2$": {"^t$": ""}, "^s3$": None}}
# A boolean leaf (``{"project": true}``) is a selection flag some tree widgets
# store; it is strict (a JSON ``true``/``false``), so no number or string is
# read as one.
# No other bounded type accepts all of these: FilterMap flattens the tree and
# rejects "*" and nested leaves, TreeSelection allows only object leaves.
#
# Every bound below is enforced at runtime by ``_coerce_filter_tree`` before
# pydantic walks the value, unlike MaxItems, which is only a declaration for
# the payload-safety check.
#
# The size bounds are set so that no tree that could ever have started a
# workflow is refused: every workflow input travels in one Temporal payload,
# whose default error limit is 2 MiB (``limit.blobSize.error``). With a 2x
# margin for a namespace that raises it, the budget is 4 MiB, and each bound is
# what a tree's JSON must exceed that budget to break:
#
# - characters (total, and so per string): every character of a key or string
#   is at least one byte of JSON, so 4 MiB of characters is at least 4 MiB;
# - keys and list items (total, and so per object and per list): each costs at
#   least three bytes of JSON (``"",``), so 1,400,000 of them is over 4 MiB.
#
# They are far above any real selection (Unity Catalog, for one, caps a
# metastore at 1,000 catalogs and a catalog at 10,000 schemas), so they bound
# the work a hostile payload can cause without refusing a stored config. Depth
# cannot be derived from size; legacy shapes nest at most four object levels
# (the previous bound), and this one is four times that.
# ---------------------------------------------------------------------------

_FILTER_TREE_BUDGET_BYTES = 4 * 1024 * 1024

FILTER_TREE_MAX_DEPTH = 16
"""Most object levels in a ``FilterTree``, the root included."""

FILTER_TREE_MAX_NODES = 1_400_000
"""Most keys and list items in one ``FilterTree``, counted over the whole tree."""

FILTER_TREE_MAX_CHILDREN = FILTER_TREE_MAX_NODES
"""Most keys in one object of a ``FilterTree`` (the whole tree's bound)."""

FILTER_TREE_MAX_LIST_ITEMS = FILTER_TREE_MAX_NODES
"""Most items in one list leaf of a ``FilterTree`` (the whole tree's bound)."""

FILTER_TREE_MAX_TOTAL_CHARS = _FILTER_TREE_BUDGET_BYTES
"""Most characters of keys, string leaves and list items in one ``FilterTree``."""

FILTER_TREE_MAX_STRING_LENGTH = FILTER_TREE_MAX_TOTAL_CHARS
"""Longest key, string leaf or list item in a ``FilterTree`` (the whole tree's bound)."""

_FilterTreeString = Annotated[str, Field(max_length=FILTER_TREE_MAX_STRING_LENGTH)]

FilterTreeNode = TypeAliasType(
    "FilterTreeNode",
    Annotated[
        dict[
            _FilterTreeString,
            Annotated[
                list[_FilterTreeString],
                MaxItems(FILTER_TREE_MAX_LIST_ITEMS),
                Field(max_length=FILTER_TREE_MAX_LIST_ITEMS),
            ]
            | _FilterTreeString
            | StrictBool
            | None
            | "FilterTreeNode",
        ],
        MaxItems(FILTER_TREE_MAX_CHILDREN),
        Field(max_length=FILTER_TREE_MAX_CHILDREN),
    ],
)


def _filter_tree_error(message: str) -> ValueError:
    """A refused tree: a bound, a shape, or (from the deny-list) a sequence.

    The message names the rule, never a key or value, and pydantic locates it
    at the field itself, so no part of the posted tree reaches the 422 body.
    """
    # conformance: ignore[E012] Pydantic validators must raise ValueError to report a validation error
    return ValueError(message)


_FILTER_TREE_SHAPE_ERROR = (
    "filter tree keys must be strings, and each value an object, a list of "
    "strings, a string, a boolean or null"
)
"""The one message for any key or leaf ``FilterTreeNode`` would refuse.

Fixed, so it names no key, value or position: the walk refuses every such
shape before pydantic's own walk, which would report one error per bad leaf,
each located by the full caller-chosen key path."""


def _check_filter_tree_entry(key: object, child: object) -> None:
    """Raise the fixed shape error unless ``FilterTreeNode`` accepts the entry."""
    if not isinstance(key, str):
        raise _filter_tree_error(_FILTER_TREE_SHAPE_ERROR)
    # ``bool`` before anything numeric: ``True`` is an ``int`` too, and
    # ``FilterTreeNode`` takes only a strict bool.
    if child is None or isinstance(child, (bool, str, dict)):
        return
    if isinstance(child, list) and all(isinstance(item, str) for item in child):
        return
    raise _filter_tree_error(_FILTER_TREE_SHAPE_ERROR)


def _filter_tree_strings(key: object, child: object) -> list[object]:
    """The key and the scalar strings directly under it, list items included."""
    if isinstance(child, list):
        if len(child) > FILTER_TREE_MAX_LIST_ITEMS:
            raise _filter_tree_error(
                f"filter tree list has more than {FILTER_TREE_MAX_LIST_ITEMS} items"
            )
        return [key, *child]
    if isinstance(child, dict):
        return [key]
    return [key, child]


def _filter_tree_chars(strings: list[object]) -> int:
    """Characters in the ``str`` members of *strings*, each within its bound."""
    total = 0
    for item in strings:
        if isinstance(item, str):
            if len(item) > FILTER_TREE_MAX_STRING_LENGTH:
                raise _filter_tree_error(
                    "filter tree string is longer than "
                    f"{FILTER_TREE_MAX_STRING_LENGTH} characters"
                )
            total += len(item)
    return total


def _check_filter_tree_bounds(value: dict[object, object]) -> None:
    """Raise ``ValueError`` when *value* exceeds a ``FilterTree`` bound, holds
    a key or leaf ``FilterTreeNode`` refuses, or holds a sequence the SDK
    filters' SQL deny-list refuses.

    Runs on the raw value before pydantic walks it, and iteratively, so an
    oversized or hostile tree is refused cheaply and cannot exhaust the stack.
    Every refusal is one ``ValueError``, which pydantic reports as a single
    error at the field itself; no message names a key or value.
    """
    nodes = 0
    chars = 0
    stack: list[tuple[dict[object, object], int]] = [(value, 1)]
    while stack:
        node, depth = stack.pop()
        if depth > FILTER_TREE_MAX_DEPTH:
            raise _filter_tree_error(
                f"filter tree nests deeper than {FILTER_TREE_MAX_DEPTH} levels"
            )
        if len(node) > FILTER_TREE_MAX_CHILDREN:
            raise _filter_tree_error(
                f"filter tree object has more than {FILTER_TREE_MAX_CHILDREN} keys"
            )
        for key, child in node.items():
            _check_filter_tree_entry(key, child)
            strings = _filter_tree_strings(key, child)
            # The key, plus each list item; a scalar leaf adds no node.
            nodes += 1 + (len(child) if isinstance(child, list) else 0)
            chars += _filter_tree_chars(strings)
            # The SDK filters' SQL deny-list, one level at a time: its own walk
            # stops at four levels, which would cap the tree's depth.
            validate_filter_no_sql_injection(
                {key: None if isinstance(child, dict) else child}
            )
            if isinstance(child, dict):
                stack.append((child, depth + 1))
        if nodes > FILTER_TREE_MAX_NODES:
            raise _filter_tree_error(
                f"filter tree has more than {FILTER_TREE_MAX_NODES} keys and items"
            )
        if chars > FILTER_TREE_MAX_TOTAL_CHARS:
            raise _filter_tree_error(
                f"filter tree holds more than {FILTER_TREE_MAX_TOTAL_CHARS} characters"
            )


def _coerce_filter_tree(value: object) -> object:
    """Prepare a posted filter tree for validation as ``FilterTreeNode``.

    - ``None`` and a blank string become ``{}`` (no filter).
    - A string holding a JSON object is decoded. Any other string (not JSON,
      or JSON of another shape) is passed through unchanged, so it fails
      validation instead of widening the filter.
    - An object is checked against every bound and against the SQL-injection
      deny-list the SDK's own filter fields apply.
    """
    if value is None:
        return {}
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return {}
        try:
            parsed = orjson.loads(stripped)
        except orjson.JSONDecodeError:
            # The value is never logged; it may hold source object names.
            return value
        if not isinstance(parsed, dict):
            return value
        value = parsed
    if isinstance(value, dict):
        _check_filter_tree_bounds(value)
    return value


FilterTree = Annotated[FilterTreeNode, BeforeValidator(_coerce_filter_tree)]
"""A legacy filter tree, bounded at every level and payload-safe.

Each key is a filter pattern or a selected node. Its value is one of:

- a nested object (the selection beneath it);
- a list of strings (patterns beneath it);
- a string, conventionally ``"*"`` (everything beneath it) or ``""``;
- a boolean (``true`` / ``false``; strict, so no number or string counts);
- ``None``.

For example::

    {"^cat$": "*", "^db$": ["^s1$"], "^lake$": {"^s2$": {"^t$": ""}, "^s3$": None}}

The value stays a plain nested ``dict``, so a config stored in that shape
validates unchanged and the app reads exactly what was posted. ``None`` and a
blank string become ``{}``, and a JSON-object string is decoded. Any other
string is rejected rather than widening the filter.

Unlike ``dict[str, Any]`` it passes the payload-safety check with no
``allow_unbounded_fields`` opt-out, and unlike ``MaxItems`` its bounds are
enforced when a payload is validated: at most ``FILTER_TREE_MAX_DEPTH`` object
levels, ``FILTER_TREE_MAX_CHILDREN`` keys per object,
``FILTER_TREE_MAX_LIST_ITEMS`` items per list, ``FILTER_TREE_MAX_NODES`` keys and
items in all, strings of at most ``FILTER_TREE_MAX_STRING_LENGTH`` characters
and ``FILTER_TREE_MAX_TOTAL_CHARS`` characters in all. Keys and strings must
pass the same SQL-injection deny-list as ``ExtractionInput``'s filters.

The walk that enforces the bounds also refuses any key that is not a string
and any leaf of another type (a number, or a list holding a non-string), so a
refused tree always yields exactly one validation error, located at the field
and naming no key or value.

The SQL extraction templates (``SqlApp``, ``SqlMetadataExtractor``) refuse an
input whose ``include_filter`` / ``exclude_filter`` is retyped as
``FilterTree``: their task inputs keep the two-level ``FilterMap`` shape, and
legacy leaves would fail or widen there. An app that types its filters as
``FilterTree`` normalises them to a ``FilterMap`` itself before calling them.

Use it for a field that receives legacy filter trees. For flat database/schema
filters use ``FilterMap``; for a tree widget whose every leaf is an object use
``TreeSelection``.
"""

# ---------------------------------------------------------------------------
# OpaqueJson: FilterTree's opaque sibling (FND-6343).
#
# Some tree-widget fields hold a value the app interprets itself and the SDK
# never reads: a selection whose leaves can be numbers or booleans, a list of
# ids that mixes strings and numbers, a nested config object, or a string the
# setup form left behind ("[object Object]", an unsubstituted "{{key}}"). Each
# app's runtime reads these its own way, and they disagree on what a sentinel
# string means, so OpaqueJson accepts any JSON value and passes it through as
# posted: it only bounds the value's size and shape.
#
# It reuses FilterTree's budget (one 4 MiB Temporal payload) and depth bound.
# Two bounds differ, for two reasons:
#
# - nodes: a list item can be a number, whose cheapest JSON is two bytes
#   ("0,"), so the node bound is half the budget rather than FilterTree's
#   third; a tree under the budget is still never refused;
# - numbers: an integer must fit in 64 bits (a Python int has no size limit,
#   and no consumer of these fields reads a wider one), and a float must be
#   finite (JSON has no NaN or infinity).
#
# It applies no SQL deny-list: the value is never a SQL filter. The SQL
# extraction templates refuse an input whose include_filter / exclude_filter
# is retyped as OpaqueJson, and the contract toolkit refuses the option there.
# ---------------------------------------------------------------------------

OPAQUE_JSON_MAX_DEPTH = FILTER_TREE_MAX_DEPTH
"""Most container (object or list) levels in an ``OpaqueJson``, the root included."""

OPAQUE_JSON_MAX_NODES = _FILTER_TREE_BUDGET_BYTES // 2
"""Most object keys and list items in one ``OpaqueJson``, over the whole value."""

OPAQUE_JSON_MAX_CHILDREN = OPAQUE_JSON_MAX_NODES
"""Most keys in one object of an ``OpaqueJson`` (the whole value's bound)."""

OPAQUE_JSON_MAX_LIST_ITEMS = OPAQUE_JSON_MAX_NODES
"""Most items in one list of an ``OpaqueJson`` (the whole value's bound)."""

OPAQUE_JSON_MAX_TOTAL_CHARS = FILTER_TREE_MAX_TOTAL_CHARS
"""Most characters of keys and strings in one ``OpaqueJson``."""

OPAQUE_JSON_MAX_STRING_LENGTH = FILTER_TREE_MAX_STRING_LENGTH
"""Longest key or string in an ``OpaqueJson`` (the whole value's bound)."""

OPAQUE_JSON_MIN_INT = -(2**63)
"""Smallest integer an ``OpaqueJson`` holds (signed 64-bit)."""

OPAQUE_JSON_MAX_INT = 2**63 - 1
"""Largest integer an ``OpaqueJson`` holds (signed 64-bit)."""

_OpaqueJsonString = Annotated[str, Field(max_length=OPAQUE_JSON_MAX_STRING_LENGTH)]

OpaqueJsonNode = TypeAliasType(
    "OpaqueJsonNode",
    Annotated[
        dict[_OpaqueJsonString, "OpaqueJsonNode"],
        MaxItems(OPAQUE_JSON_MAX_CHILDREN),
        Field(max_length=OPAQUE_JSON_MAX_CHILDREN),
    ]
    | Annotated[
        list["OpaqueJsonNode"],
        MaxItems(OPAQUE_JSON_MAX_LIST_ITEMS),
        Field(max_length=OPAQUE_JSON_MAX_LIST_ITEMS),
    ]
    | _OpaqueJsonString
    | StrictBool
    | Annotated[StrictInt, Field(ge=OPAQUE_JSON_MIN_INT, le=OPAQUE_JSON_MAX_INT)]
    | Annotated[StrictFloat, Field(allow_inf_nan=False)]
    | None,
)

_OPAQUE_JSON_SHAPE_ERROR = (
    "opaque JSON keys must be strings, and each value an object, a list, a "
    "string, a 64-bit integer, a finite number, a boolean or null"
)
"""The one message for any key or value ``OpaqueJsonNode`` would refuse.

Fixed, so it names no key, value or position (see ``_FILTER_TREE_SHAPE_ERROR``)."""


def _opaque_json_scalar_chars(value: object) -> int:
    """Characters *value* adds to the budget; raise unless it is a JSON scalar.

    ``bool`` is tested before ``int``: ``True`` is an ``int`` too, and stays a
    boolean.
    """
    if isinstance(value, str):
        if len(value) > OPAQUE_JSON_MAX_STRING_LENGTH:
            raise _filter_tree_error(
                "opaque JSON string is longer than "
                f"{OPAQUE_JSON_MAX_STRING_LENGTH} characters"
            )
        return len(value)
    if value is None or isinstance(value, bool):
        return 0
    if isinstance(value, int):
        if not OPAQUE_JSON_MIN_INT <= value <= OPAQUE_JSON_MAX_INT:
            raise _filter_tree_error(_OPAQUE_JSON_SHAPE_ERROR)
        return 0
    if isinstance(value, float):
        if not math.isfinite(value):
            raise _filter_tree_error(_OPAQUE_JSON_SHAPE_ERROR)
        return 0
    raise _filter_tree_error(_OPAQUE_JSON_SHAPE_ERROR)


def _check_opaque_json_container(
    node: dict[object, object] | list[object], depth: int
) -> None:
    """Raise unless a container at *depth* is within the depth and size bounds."""
    if depth > OPAQUE_JSON_MAX_DEPTH:
        raise _filter_tree_error(
            f"opaque JSON nests deeper than {OPAQUE_JSON_MAX_DEPTH} levels"
        )
    if isinstance(node, dict) and len(node) > OPAQUE_JSON_MAX_CHILDREN:
        raise _filter_tree_error(
            f"opaque JSON object has more than {OPAQUE_JSON_MAX_CHILDREN} keys"
        )
    if isinstance(node, list) and len(node) > OPAQUE_JSON_MAX_LIST_ITEMS:
        raise _filter_tree_error(
            f"opaque JSON list has more than {OPAQUE_JSON_MAX_LIST_ITEMS} items"
        )


def _check_opaque_json_bounds(value: object) -> None:
    """Raise ``ValueError`` when *value* exceeds an ``OpaqueJson`` bound or
    holds a key or value that is not JSON.

    Runs on the raw value before pydantic walks it, iteratively, so an
    oversized or hostile value is refused cheaply and cannot exhaust the
    stack. The node bound is checked before a container's children are queued,
    so the queue never outgrows it. Every refusal is one ``ValueError``,
    reported as a single error at the field; no message names a key or value.
    """
    nodes = 0
    chars = 0
    stack: list[tuple[object, int]] = [(value, 1)]
    while stack:
        node, depth = stack.pop()
        if not isinstance(node, (dict, list)):
            chars += _opaque_json_scalar_chars(node)
        else:
            _check_opaque_json_container(node, depth)
            nodes += len(node)
            if nodes > OPAQUE_JSON_MAX_NODES:
                raise _filter_tree_error(
                    f"opaque JSON has more than {OPAQUE_JSON_MAX_NODES} keys and items"
                )
            if isinstance(node, list):
                stack.extend((item, depth + 1) for item in node)
            else:
                for key, child in node.items():
                    if not isinstance(key, str):
                        raise _filter_tree_error(_OPAQUE_JSON_SHAPE_ERROR)
                    chars += _opaque_json_scalar_chars(key)
                    stack.append((child, depth + 1))
        if chars > OPAQUE_JSON_MAX_TOTAL_CHARS:
            raise _filter_tree_error(
                f"opaque JSON holds more than {OPAQUE_JSON_MAX_TOTAL_CHARS} characters"
            )


def _coerce_opaque_json(value: object) -> object:
    """Prepare a posted value for validation as ``OpaqueJsonNode``.

    - ``None`` and a blank string become ``{}`` (no value).
    - A string holding a JSON object or array is decoded, so a form that posts
      the value as JSON text validates the same as one that posts it as JSON.
    - Any other string, a sentinel such as ``"[object Object]"`` or ``"{{key}}"``
      included, is kept exactly as posted: the app decides what it means.
    - The result is checked against every bound.
    """
    if value is None:
        return {}
    if isinstance(value, str):
        if len(value) > OPAQUE_JSON_MAX_STRING_LENGTH:
            raise _filter_tree_error(
                "opaque JSON string is longer than "
                f"{OPAQUE_JSON_MAX_STRING_LENGTH} characters"
            )
        stripped = value.strip()
        if not stripped:
            return {}
        if stripped[0] in "{[":
            try:
                parsed = orjson.loads(stripped)
            except orjson.JSONDecodeError:
                # Not JSON after all: kept as the string it is. The value is
                # never logged; it may hold source object names.
                parsed = None
            if isinstance(parsed, (dict, list)):
                value = parsed
    _check_opaque_json_bounds(value)
    return value


OpaqueJson = Annotated[OpaqueJsonNode, BeforeValidator(_coerce_opaque_json)]
"""Any JSON value the app interprets itself, bounded at every level and payload-safe.

Use it for a field, usually a tree widget's selection, whose value the SDK
never reads and whose shape is the app's own: nested objects and lists with
strings, numbers, booleans or ``null`` at the leaves, for example::

    {"root": {"D|domain-1,RDU|unit-1": {"P|project-1": {}, "P|project-2": True}}}
    {"warehouse-1": {"retries": 3, "ratio": 0.5}}
    ["3", 4]

The value reaches the app as posted. Two forms are normalised:

- ``None`` and a blank string become ``{}``;
- a string holding a JSON object or array is decoded.

Any other string is kept exactly as posted, including the setup form's
``"[object Object]"`` and an unsubstituted ``"{{key}}"`` placeholder: apps read
those differently (as "no selection", or as an error), so the SDK does not
choose for them. An app that must refuse one does so in its own validator.

Unlike ``dict[str, Any]`` it passes the payload-safety check with no
``allow_unbounded_fields`` opt-out, and its bounds are enforced when a payload
is validated: at most ``OPAQUE_JSON_MAX_DEPTH`` object or list levels,
``OPAQUE_JSON_MAX_CHILDREN`` keys per object, ``OPAQUE_JSON_MAX_LIST_ITEMS``
items per list, ``OPAQUE_JSON_MAX_NODES`` keys and items in all, strings of at
most ``OPAQUE_JSON_MAX_STRING_LENGTH`` characters and
``OPAQUE_JSON_MAX_TOTAL_CHARS`` characters in all, integers between
``OPAQUE_JSON_MIN_INT`` and ``OPAQUE_JSON_MAX_INT``, and finite floats. Keys
must be strings. Every refusal is one validation error, located at the field
and naming no key or value. The JSON schema it publishes accepts any JSON
value, with the per-string, per-object, per-list and integer bounds.

It applies no SQL deny-list, so it is not a filter type. On an
``ExtractionInput`` / ``ExtractionTaskInput`` subclass that retypes
``include_filter`` / ``exclude_filter`` as ``OpaqueJson`` the inherited
deny-list and regex checks still run (they are skipped only for
``FilterTree``), and the SQL extraction templates refuse such an input. For a filter tree use ``FilterTree``; for a tree
whose every leaf is an object use ``TreeSelection``.
"""

# Backward-compatible aliases: the deny-list moved to ``common.sql_filters``
# in BLDX-518 so the same validation can be applied to raw-dict helper
# callers (``prepare_query``, ``prepare_filters``, ``get_database_names``)
# that bypass Pydantic. Keep the underscore-prefixed name re-exported so
# any in-tree import path remains valid.
_validate_filter_no_sql_injection = validate_filter_no_sql_injection

_FILTER_FIELD_JSON_SCHEMA_EXTRA: dict[str, JsonValue] = {
    "x-accepted-before-validation": [
        "dict[str, list[str]]",
        "APITree-style dict[str, dict]",
        "list[str]",
        "str",
        "None",
    ]
}


def _normalize_tree_filter_value(v: dict[str, Any]) -> dict[str, Any]:
    """Normalize APITree-style selections to the existing FilterMap shape.

    APITree widgets can emit ``{"catalog": {"db": {}}}`` while the SDK
    filter contract is ``{"catalog": ["db"]}``. Preserve existing list and
    string values; only collapse immediate object children to their selected
    keys. Callers must validate ``v`` before invoking; this helper does not
    re-check deeper descendants because they are dropped during normalization
    and the SDK filter contract is catalog/schema-level.
    """
    normalized: dict[str, Any] = {}
    changed = False
    for key, value in v.items():
        if isinstance(value, dict):
            normalized[key] = list(value.keys())
            changed = True
        else:
            normalized[key] = value
    return normalized if changed else v


def _coerce_filter_value(v: Any) -> Any:
    """Coerce filter input to FilterMap | str.

    - ``dict`` → pass through (structured filter map from AE)
    - ``dict[str, dict]`` → normalize APITree selections to
      ``dict[str, list[str]]``
    - ``list`` → wrap as ``{".*": <list>}``
    - ``str`` → normalise the legacy quoted-CSV shape (``'"A","B"'`` →
      ``'A|B'``) so migrated workflow specs from the pre-v3 SaaS-agent
      world still validate; JSON-encoded filter strings and plain
      regex values pass through unchanged (see
      :func:`application_sdk.common.sql_filters.normalize_legacy_filter_value`).
    - ``None`` → empty string
    """
    if v is None:
        return ""
    if isinstance(v, list):
        return {".*": v}
    if isinstance(v, str):
        return normalize_legacy_filter_value(v)
    if isinstance(v, dict):
        # Validate before flattening so deeper APITree descendants that are not
        # represented in FilterMap cannot hide unsafe strings.
        validate_filter_no_sql_injection(v)
        return _normalize_tree_filter_value(v)
    return v


def _is_sdk_sql_filter_field(
    cls: type,
    field_name: str | None,
    marker: dict[str, JsonValue] = _FILTER_FIELD_JSON_SCHEMA_EXTRA,
) -> bool:
    """Return True when a subclass still uses the SDK-owned filter field."""
    if field_name is None:
        return False
    field = cls.model_fields.get(field_name)
    return field is not None and field.json_schema_extra == marker


def _annotation_holds_filter_tree(annotation: object) -> bool:
    """Whether *annotation* is, or wraps, ``FilterTreeNode`` (``FilterTree``)."""
    if annotation is FilterTreeNode:
        return True
    return any(_annotation_holds_filter_tree(arg) for arg in get_args(annotation))


def _is_filter_tree_field(cls: type, field_name: str | None) -> bool:
    """Return True when a subclass retyped an SDK filter field as ``FilterTree``.

    The field must have left the SDK declaration (``_is_sdk_sql_filter_field``
    is False) and its annotation must hold ``FilterTree``, so a field retyped to
    ``TreeSelection`` or a plain ``str`` is not matched.
    """
    if field_name is None or _is_sdk_sql_filter_field(cls, field_name):
        return False
    field = cls.model_fields.get(field_name)
    return field is not None and _annotation_holds_filter_tree(field.annotation)


def _filter_tree_filter_fields(cls: type) -> list[str]:
    """The ``include_filter`` / ``exclude_filter`` fields *cls* retyped as ``FilterTree``."""
    return [
        name
        for name in ("include_filter", "exclude_filter")
        if _is_filter_tree_field(cls, name)
    ]


def _annotation_holds_opaque_json(annotation: object) -> bool:
    """Whether *annotation* is, or wraps, ``OpaqueJsonNode`` (``OpaqueJson``)."""
    if annotation is OpaqueJsonNode:
        return True
    return any(_annotation_holds_opaque_json(arg) for arg in get_args(annotation))


def _opaque_json_filter_fields(cls: type) -> list[str]:
    """The ``include_filter`` / ``exclude_filter`` fields *cls* retyped as ``OpaqueJson``.

    ``OpaqueJson`` applies no SQL deny-list and keeps any JSON leaf, so the
    SQL extraction templates refuse such an input, as they refuse ``FilterTree``.
    """
    fields = getattr(cls, "model_fields", {})
    return [
        name
        for name in ("include_filter", "exclude_filter")
        if name in fields
        and not _is_sdk_sql_filter_field(cls, name)
        and _annotation_holds_opaque_json(fields[name].annotation)
    ]


class ExtractionInput(Input):
    """Top-level input for a SQL metadata extraction run."""

    preflight_credential_refs: ClassVar[dict[str, str]] = {}
    """Opt-in map of ``{ref_name: guid_field}`` for multi-credential apps.

    Single-credential apps leave this empty: the injected preflight gate resolves
    the one top-level ``extraction_method``/``credential_guid``/``agent_json``
    triple as usual. Apps whose per-auth-type guids live in separate top-level
    fields (e.g. ``{"api": "api_credential_guid", "object_store":
    "object_store_credential_guid"}``) declare them here; the gate then resolves
    each one — applying its single fail-open taxonomy — and hands the handler the
    results via ``PreflightInput.credentials_by_name``. A ``ClassVar`` so it stays
    out of ``model_fields`` and the credential-resolvable snapshot."""

    workflow_id: str = ""
    """Temporal workflow ID for this run."""

    connection: ConnectionRef = Field(default_factory=ConnectionRef)
    """Typed connection reference (qualified name, name, admin users, etc.)."""

    credential_guid: str = ""
    """GUID of credentials stored in the secret store."""

    credential_ref: CredentialRef | None = None
    """Typed credential reference — preferred over credential_guid for new apps."""

    extraction_method: str = ""
    """``"agent"`` or ``"direct"``. Empty defaults to direct."""

    agent_json: AgentCredentialSpec | None = None
    """Typed agent credential spec. Non-None when extraction_method is agent.

    Accepts a JSON string, dict, or :class:`AgentCredentialSpec` on input —
    the spec's model validator normalises all three forms.
    """

    # Declared *before* ``_normalize_ae_payload`` so it runs *after* it:
    # pydantic applies ``mode="before"`` model validators in reverse definition
    # order, and this one must see the ``agent_json`` that validator lifts out
    # of a nested AE ``metadata`` block.
    @model_validator(mode="before")
    @classmethod
    def _normalize_agent_json(cls, data: Any) -> Any:
        """Canonicalise ``agent_json`` to the declared spec type, or ``None``.

        AE replays whatever the connection record carries, which for eleven
        marketplace packages is a placeholder blob that coerces to a dict but
        fails typed validation. One ingress normaliser decides that for every
        reader (see :mod:`application_sdk.credentials.ingress`); this contract
        just applies it, so a placeholder lands as ``None`` instead of failing
        the whole extraction input.

        Validated against the *declared* field type, so a connector that
        narrows ``agent_json`` to its own :class:`AgentCredentialSpec` subclass
        gets that subclass — and its stricter validation.
        """
        if not isinstance(data, dict) or "agent_json" not in data:
            return data
        return {
            **data,
            "agent_json": normalize_agent_json(
                data["agent_json"], spec_type=declared_agent_spec_type(cls)
            ),
        }

    # Declared *before* ``_normalize_ae_payload`` so it runs *after* it (same
    # reverse-order rule as ``_normalize_agent_json`` above): the nested
    # ``metadata["exclude-table-regex"]`` shape is lifted to the flat
    # ``exclude_table_regex`` key by that validator first, so routing only ever
    # has to read the flat key.
    @model_validator(mode="before")
    @classmethod
    def _route_exclude_table_regex(cls, data: Any) -> Any:
        """Route the connector form's ``exclude_table_regex`` into ``temp_table_regex``.

        The contract toolkit emits the "Exclude regex for tables & views" form
        field as ``exclude-table-regex`` → workflow arg ``exclude_table_regex``;
        the SDK has always called the same filter ``temp_table_regex`` and only
        ever reads that name when rendering the ``{temp_table_regex_sql}``
        fragment. Copying the value across *before* field validation means it
        goes through ``temp_table_regex``'s pattern, legacy-CSV and
        SQL-injection validators exactly as a directly supplied value would.

        An explicitly supplied, non-empty ``temp_table_regex`` wins. ``None``
        (a null form value) is treated as unset rather than failing the
        ``str`` field — before this field was declared, the key was dropped as
        unknown and a null never reached validation.
        """
        if not isinstance(data, dict) or "exclude_table_regex" not in data:
            return data
        value = data["exclude_table_regex"]
        if value is None:
            data = {**data, "exclude_table_regex": ""}
            return data
        if value and not data.get("temp_table_regex"):
            data = {**data, "temp_table_regex": value}
        return data

    @model_validator(mode="before")
    @classmethod
    def _normalize_ae_payload(cls, data: Any) -> Any:
        """Lift fields from nested ``metadata{}`` and normalize hyphenated keys.

        AE payloads nest config fields (``extraction_method``, ``agent_json``,
        ``credential_guid``, filters, etc.) inside a ``metadata`` dict and may
        use hyphenated key names. This validator promotes them to the top level
        with underscored names so Pydantic can map them to fields.
        """
        if not isinstance(data, dict):
            return data

        # AE passes connection as a JSON string when {{connection}} is substituted.
        # Parse it to a dict so Pydantic can build ConnectionRef correctly.
        # Without this, connection.attributes.qualified_name stays empty and the
        # publish step receives an empty connection_qualified_name.
        raw_conn = data.get("connection")
        if isinstance(raw_conn, str) and raw_conn.strip().startswith("{"):
            try:
                data = {**data, "connection": orjson.loads(raw_conn)}
            # conformance: ignore[E002] connection field isn't JSON; leave as-is for Pydantic to validate
            except (orjson.JSONDecodeError, ValueError):
                pass

        field_names = set(cls.model_fields)
        updates: dict[str, Any] = {}

        metadata = data.get("metadata")
        if isinstance(metadata, dict):
            for key, value in metadata.items():
                underscore_key = key.replace("-", "_")
                if underscore_key in field_names and not data.get(underscore_key):
                    updates[underscore_key] = value

        for key, value in data.items():
            if "-" not in key:
                continue
            underscore_key = key.replace("-", "_")
            if underscore_key in field_names and not data.get(underscore_key):
                updates[underscore_key] = value

        if updates:
            data = {**data, **updates}
        return data

    output_prefix: str = ""
    """Object store prefix for all output artifacts."""

    output_path: str = ""
    """Local or object store path for output files."""

    exclude_filter: FilterMap | str = Field(
        default="", json_schema_extra=_FILTER_FIELD_JSON_SCHEMA_EXTRA
    )
    """Filter for excluding schemas/tables.

    Accepts:
    - ``dict[str, list[str]]`` — structured filter map from AE
    - APITree-style ``dict[str, dict]`` — normalized to ``dict[str, list[str]]``
    - ``str`` — JSON string or raw regex (backward compat)
    - ``None`` → empty string

    APITree inputs are accepted in the before-validator and stored as the
    normalized ``dict[str, list[str]]`` shape.
    """

    include_filter: FilterMap | str = Field(
        default="", json_schema_extra=_FILTER_FIELD_JSON_SCHEMA_EXTRA
    )
    """Filter for including schemas/tables.

    Accepts:
    - ``dict[str, list[str]]`` — structured filter map from AE
    - APITree-style ``dict[str, dict]`` — normalized to ``dict[str, list[str]]``
    - ``str`` — JSON string or raw regex (backward compat)
    - ``None`` → empty string

    APITree inputs are accepted in the before-validator and stored as the
    normalized ``dict[str, list[str]]`` shape.
    """

    temp_table_regex: Annotated[str, Field(pattern=SAFE_FILTER_PATTERN)] = ""
    """Regex pattern for table/view names to exclude from extraction.

    Substituted into the app's ``extract_temp_table_regex_table_sql`` fragment
    (``{exclude_table_regex}``) and injected as ``{temp_table_regex_sql}``.
    Also populated from :attr:`exclude_table_regex` when this is unset."""

    exclude_table_regex: Annotated[str, Field(pattern=SAFE_FILTER_PATTERN)] = ""
    """Form-key name of :attr:`temp_table_regex` (FND-2733).

    The contract toolkit emits the "Exclude regex for tables & views" form
    field as the workflow arg ``exclude_table_regex``. A non-empty value is
    copied into ``temp_table_regex`` before validation (an explicit
    ``temp_table_regex`` wins), so it passes the same pattern, legacy-CSV and
    SQL-injection validators. Read ``temp_table_regex``, not this field, when
    rendering SQL."""

    source_tag_prefix: str = ""
    """Tag prefix for source-level metadata."""

    @field_validator("include_filter", "exclude_filter", mode="before")
    @classmethod
    def _coerce_filter(cls, v: Any, info: ValidationInfo) -> Any:
        if not _is_sdk_sql_filter_field(cls, info.field_name):
            return v
        return _coerce_filter_value(v)

    @field_validator("temp_table_regex", "exclude_table_regex", mode="before")
    @classmethod
    def _normalize_temp_table_legacy(cls, v: Any) -> Any:
        # Translate the pre-v3 quoted-CSV shape (``'"A","B"'``) to a
        # valid v3 alternation regex (``'A|B'``) before the
        # ``Field(pattern=SAFE_FILTER_PATTERN)`` check runs.
        # Non-string inputs and v3-shape strings pass through.
        return normalize_legacy_filter_value(v)

    @field_validator("include_filter", "exclude_filter", mode="after")
    @classmethod
    def _validate_no_sql_injection(
        cls, v: FilterMap | str, info: ValidationInfo
    ) -> FilterMap | str:
        # A subclass that retyped the field as ``FilterTree`` has already run
        # the deny-list at every level of the tree, under FilterTree's own
        # depth bound. This walk stops at four levels and would cap the tree
        # there, so it is skipped; the regex-syntax check below stays.
        if not _is_filter_tree_field(cls, info.field_name):
            _validate_filter_no_sql_injection(v)
        # FND-501: a pattern no regex dialect compiles is rejected at
        # submission, not at engine time.
        return validate_filter_regex_syntax(v)

    # Also bound to ``exclude_table_regex`` so a connector subclass that
    # redeclares it as a plain ``str`` (every toolkit-generated
    # ``AppInputContract`` does today) still gets the injection check —
    # Pydantic applies inherited field validators by field name.
    @field_validator("temp_table_regex", "exclude_table_regex", mode="after")
    @classmethod
    def _validate_temp_table_no_sql_injection(cls, v: str) -> str:
        validate_filter_no_sql_injection(v)
        validate_filter_regex_syntax(v)
        return v


_TREE_FILTER_FIELD_JSON_SCHEMA_EXTRA: dict[str, JsonValue] = {
    "x-accepted-before-validation": ["APITree-style nested dict", "str", "None"]
}


def _coerce_tree_filter_value(v: Any) -> Any:
    """Coerce filter input to ``TreeSelection | str`` without collapsing the tree.

    ``None`` becomes ``""`` and a legacy quoted-CSV string is normalised, as in
    :func:`_coerce_filter_value`. A JSON-object string, the shape the Automation
    Engine sends, is decoded so the tree is validated as ``TreeSelection``; any
    other string stays a string. A dict keeps every level. A list, or a dict with
    list values, is a ``FilterMap`` of regex patterns rather than a selection of
    named nodes, so it is passed through for ``TreeSelection`` to refuse instead
    of being mapped onto tree keys.
    """
    if v is None:
        return ""
    if not isinstance(v, str):
        return v
    normalized = normalize_legacy_filter_value(v)
    if not normalized.lstrip().startswith("{"):
        return normalized
    try:
        parsed = orjson.loads(normalized)
    except orjson.JSONDecodeError:
        _logger.debug("Tree filter string is not valid JSON; keeping it as a string")
        return normalized
    return parsed if isinstance(parsed, dict) else normalized


class TreeSelectionExtractionInput(ExtractionInput):
    """``ExtractionInput`` whose include/exclude filters are tree-widget selections.

    ``ExtractionInput`` types the filters as ``FilterMap | str`` and collapses an
    APITree selection to two levels. Apps whose picker emits a deeper tree
    (``{catalog: {namespace: {table: {}}}}``) and that read the filter themselves
    extend this class instead: the filters are ``TreeSelection | str`` and keep
    every level. A JSON-object string is decoded into the tree; ``None`` and other
    strings are handled as in ``ExtractionInput``. The SQL-injection check still
    applies (it refuses nesting deeper than its depth limit). This class is for
    apps that read the filters directly: the SQL extraction templates refuse it,
    because their task inputs keep two levels. The contract toolkit selects it when the
    ``include-filter`` / ``exclude-filter`` widgets set ``treeSelection = true``.
    """

    exclude_filter: TreeSelection | str = Field(  # pyright: ignore[reportIncompatibleVariableOverride]
        default="", json_schema_extra=_TREE_FILTER_FIELD_JSON_SCHEMA_EXTRA
    )
    """Selection to exclude: an APITree-style nested dict, or a string."""

    include_filter: TreeSelection | str = Field(  # pyright: ignore[reportIncompatibleVariableOverride]
        default="", json_schema_extra=_TREE_FILTER_FIELD_JSON_SCHEMA_EXTRA
    )
    """Selection to include: an APITree-style nested dict, or a string."""

    @field_validator("include_filter", "exclude_filter", mode="before")
    @classmethod
    def _coerce_filter(cls, v: Any, info: ValidationInfo) -> Any:
        if not _is_sdk_sql_filter_field(
            cls, info.field_name, _TREE_FILTER_FIELD_JSON_SCHEMA_EXTRA
        ):
            return v
        return _coerce_tree_filter_value(v)


class ExtractionOutput(Output, PublishInputMixin):
    """Top-level output from a SQL metadata extraction run."""

    workflow_id: str = ""
    success: bool = False
    """Whether the run succeeded; derived from ``status`` and ``error`` when unset.

    Prefer :attr:`status`, which every
    :class:`~application_sdk.contracts.base.Output` carries. Deriving it (see
    ``_derive_success``) keeps the two outcome fields from disagreeing on a
    default-built output. A caller that sets it explicitly keeps its value."""
    databases_extracted: int = 0
    schemas_extracted: int = 0
    tables_extracted: int = 0
    views_extracted: int = 0
    columns_extracted: int = 0
    procedures_extracted: int = 0
    processes_extracted: int = 0
    records_uploaded: int = 0
    error: str = ""
    output_path: str = ""
    """Resolved local base path used during extraction. Subclasses that need
    additional output prefixes (e.g. lineage-specific dirs) can derive them
    from this field instead of re-calling workflow.info()."""

    transformed_files: Annotated[
        list[FileReference], MaxItems(1000), AssetArtifact()
    ] = Field(default_factory=list)
    """The producer's declaration of what the transform step actually wrote.

    One durable ``FileReference`` per entity that transformed at least one
    record, exactly as the matching ``transform_*`` task returned it —
    ``transformed/<entity>/entities.json`` for the v3 ``SqlApp`` template.
    Entities that transformed zero rows contribute nothing.

    Populated by ``SqlApp.run()``. A ``run()`` that does not set it — a
    connector override, or one of the deprecated v2 extractor templates —
    leaves it empty, so read an empty list as "this run declared nothing",
    not as "this run produced nothing". From ``SqlApp.run()`` the two
    coincide.

    Why this exists alongside :attr:`transformed_data_prefix` (FND-1790):
    the prefix is publish's contract and is walked, and a walk cannot tell a
    short tree from a small one — three of four entities present looks
    identical to a run that only had three.  These refs are the expected set
    the prefix can be checked against.  ``SqlApp.run()`` checks them itself
    via ``App.verify_refs`` before returning; they are surfaced here so a
    connector's own Atlan bridge can hand each ref to ``App.upload(ref=...)``
    instead of scanning a directory that, on a fanned-out run, was written by
    pods this one never shared a filesystem with.

    ``transformed_data_prefix`` is unchanged and remains the field publish
    reads — these refs supplement it, they do not replace it.

    **Declared by the model, not by the app** (FND-1863).  This field is the
    SDK's own: it is declared here, populated by ``SqlApp.run()``, and written
    by ``SqlApp.transform_entity`` — no connector authors any part of it.  The
    :class:`~application_sdk.contracts.types.AssetArtifact` marker says so, and
    it is what keeps every SQL connector from having to hand-write an
    ``artifactSchemas`` envelope for an artifact the SDK already validates
    against the full ``pyatlan_v9`` ``Asset`` backbone on the upload path.  The
    marker upgrades the boundary check to that same model rather than turning it
    off; see the marker's own docstring for why a field map is the wrong
    instrument here.
    """

    @model_validator(mode="after")
    def _derive_success(self) -> ExtractionOutput:
        """Stamp an unset ``success`` from ``status`` and ``error``.

        ``status`` is inherited from ``Output`` and defaults to ``SUCCESS``;
        ``success`` used to default to ``False``. ``SqlApp.run()`` sets
        neither, so every successful run serialized as
        ``{"status": "success", "success": false}``, and a consumer branching
        on ``success`` read a pass as a failure.

        Unset, ``success`` is true unless the run reports ``FAILURE`` or
        carries an ``error``. ``PARTIAL_SUCCESS`` counts as a success: the
        run produced usable output. An explicitly set ``success`` is kept, so
        a payload deserialized from Temporal history round-trips unchanged.
        """
        if "success" not in self.model_fields_set:
            self.success = self.status is not OutputStatus.FAILURE and not self.error
        return self


class ExtractionTaskInput(Input):
    """Fields shared by all per-task inputs derived from ExtractionInput.

    Rather than passing a workflow_args dict[str, Any] blob, each task receives
    exactly the typed fields it needs, constructed from the top-level ExtractionInput
    by the run() method.
    """

    workflow_id: str = ""
    connection: ConnectionRef = Field(default_factory=ConnectionRef)
    credential_guid: str = ""
    credential_ref: CredentialRef | None = None
    output_prefix: str = ""
    output_path: str = ""
    exclude_filter: FilterMap | str = Field(
        default="", json_schema_extra=_FILTER_FIELD_JSON_SCHEMA_EXTRA
    )
    include_filter: FilterMap | str = Field(
        default="", json_schema_extra=_FILTER_FIELD_JSON_SCHEMA_EXTRA
    )
    temp_table_regex: Annotated[str, Field(pattern=SAFE_FILTER_PATTERN)] = ""
    source_tag_prefix: str = ""

    @field_validator("include_filter", "exclude_filter", mode="before")
    @classmethod
    def _coerce_filter(cls, v: Any, info: ValidationInfo) -> Any:
        if not _is_sdk_sql_filter_field(cls, info.field_name):
            return v
        return _coerce_filter_value(v)

    @field_validator("temp_table_regex", mode="before")
    @classmethod
    def _normalize_temp_table_legacy(cls, v: Any) -> Any:
        return normalize_legacy_filter_value(v)

    @field_validator("include_filter", "exclude_filter", mode="after")
    @classmethod
    def _validate_no_sql_injection(
        cls, v: FilterMap | str, info: ValidationInfo
    ) -> FilterMap | str:
        # A subclass that retyped the field as ``FilterTree`` has already run
        # the deny-list at every level of the tree, under FilterTree's own
        # depth bound. This walk stops at four levels and would cap the tree
        # there, so it is skipped; the regex-syntax check below stays.
        if not _is_filter_tree_field(cls, info.field_name):
            _validate_filter_no_sql_injection(v)
        # FND-501: a pattern no regex dialect compiles is rejected at
        # submission, not at engine time.
        return validate_filter_regex_syntax(v)

    @field_validator("temp_table_regex", mode="after")
    @classmethod
    def _validate_temp_table_no_sql_injection(cls, v: str) -> str:
        validate_filter_no_sql_injection(v)
        validate_filter_regex_syntax(v)
        return v


class FetchDatabasesInput(ExtractionTaskInput):
    """Input for fetching databases from the source."""


class FetchDatabasesOutput(Output):
    """Output from fetching databases."""

    databases: Annotated[list[str], MaxItems(10000)] = Field(default_factory=list)
    chunk_count: int = 0
    total_record_count: int = 0


class FetchSchemasInput(ExtractionTaskInput):
    """Input for fetching schemas from the source."""


class FetchSchemasOutput(Output):
    """Output from fetching schemas."""

    schemas: Annotated[list[str], MaxItems(10000)] = Field(default_factory=list)
    chunk_count: int = 0
    total_record_count: int = 0


class FetchTablesInput(ExtractionTaskInput):
    """Input for fetching tables from the source."""


class FetchTablesOutput(Output):
    """Output from fetching tables."""

    tables: Annotated[list[str], MaxItems(100000)] = Field(default_factory=list)
    chunk_count: int = 0
    total_record_count: int = 0


class FetchColumnsInput(ExtractionTaskInput):
    """Input for fetching columns from the source."""


class FetchColumnsOutput(Output):
    """Output from fetching columns."""

    chunk_count: int = 0
    total_record_count: int = 0


class FetchProceduresInput(ExtractionTaskInput):
    """Input for fetching stored procedures from the source."""


class FetchProceduresOutput(Output):
    """Output from fetching stored procedures."""

    chunk_count: int = 0
    total_record_count: int = 0


class FetchViewsInput(ExtractionTaskInput):
    """Input for fetching views from the source."""


class FetchViewsOutput(Output):
    """Output from fetching views."""

    chunk_count: int = 0
    total_record_count: int = 0


class PrimeAuthOutput(Output):
    """Output from the ``prime_sql_auth`` task (BLDX-1295).

    The task itself is a single serial probe — it issues one ``SELECT 1``
    to populate the SQL server's auth cache (notably MySQL 8's
    ``caching_sha2_password``) before the parallel ``extract_entity``
    burst.

    Failure-as-data contract:
        ``prime_sql_auth`` deliberately catches probe exceptions and
        reports them as ``success=False`` on this output rather than
        raising. ``run()`` inspects ``success`` and short-circuits with
        a structured ``AuthError`` before the parallel extract burst.

        Why return-not-raise: the failure mode this task targets is
        cache-cold auth rejection (``Access denied``). Retrying that
        through Temporal's activity-level retry just stacks the source's
        ``failed_login_attempts`` counter — i.e. accelerates the lockout
        cycle the prime was added to prevent. Returning structured
        failure to ``run()`` makes the short-circuit explicit, keeps
        the contextual error visible in Temporal activity-complete
        events, and removes the auto-retry that was actively harmful.
    """

    duration_ms: float = 0.0
    """Wall-clock time spent on the probe connection + ``SELECT 1`` + close.

    Keeps a ``0.0`` default rather than the "not measured" sentinel its
    ``PreflightCheck`` cousin uses: this field has exactly one producer
    (``prime_sql_auth``), which stamps it on both the success and the failure
    path, so the default is never observed on the wire. The sentinel exists for
    app-authored fields a handler may simply never set.
    """

    success: bool = True
    """Whether the probe completed cleanly. ``False`` means the probe
    raised; ``run()`` will short-circuit the workflow with an
    ``AuthError`` carrying ``error_type`` / ``error_message``."""

    failure: FailureDetails | None = None
    """Typed classification of the probe failure, produced inside
    ``prime_sql_auth`` while the live exception and its ``__cause__``
    chain are still available. ``None`` on success.

    This is the authoritative field. ``run()`` rebuilds the typed error
    from it, and wire consumers can read ``category`` / ``audience`` /
    ``retryable`` directly off the activity result without re-deriving
    them from a class name. Mirrors ``PreflightCheck.error``, the
    SDK's existing typed-failure field.

    Why it exists: ``error_type`` / ``error_message`` describe whatever
    exception reached the ``except`` clause, which on the default client
    path is always ``BaseSQLClient.get_results``' catch-all wrapper — the
    same class and the same fixed message for a DNS failure, a TLS
    error and a credential rejection alike. Classifying from those two
    strings therefore cannot discriminate anything."""

    error_type: str | None = None
    """Exception class name of the probe failure's **root cause** (e.g.
    ``OperationalError``), not of the SDK wrapper around it. ``None`` on
    success. Retained for backward compatibility and for logs; prefer
    ``failure``."""

    error_message: str | None = None
    """Truncated, secret-redacted message of the probe failure's **root
    cause**. ``None`` on success. Redacted at the point of capture
    (``redact_secrets``) because the root driver message can embed a
    connection string; do not assume a later layer sanitises it."""


class ExtractionTaskOutput(Output):
    """Output from a per-entity ``extract_*`` task.

    Returned by ``SqlApp.extract_entity`` so the matching ``transform_*``
    activity can consume the raw output via the ``FileReference``
    contract rather than reading from local FS directly.

    Cross-worker contract:
        ``raw_file`` is an ephemeral ``FileReference`` pointing at the
        locally-written raw output. The activity interceptor
        auto-uploads it to the object store after the extract activity
        completes and marks it durable. ``run()`` then threads that
        durable ref into the matching transform's ``TransformInput`` —
        the interceptor materialises it onto the transform-worker's
        local filesystem before the transform activity runs, with
        SHA-256 sidecar verification (so the transform sees a
        verified-fresh local copy even when it lands on a different
        pod than the extract).

    File vs directory: a ``FileReference`` can point at either a single
    file or a directory — the interceptor handles both shapes. The v3
    ``SqlApp.extract_entity`` writes exactly one JSONL
    output (``raw/<entity>/records.json``) per entity per run, so the
    ref it produces is a single-file ref. A future connector that
    needs multi-file output (chunked extracts, partitioned writes)
    should write its files under a run-scoped directory (e.g.
    ``raw/<entity>/<run_id>/``) and return a ``FileReference`` pointing
    at that directory — no new contract field needed, the interceptor
    already supports directory refs.
    """

    typename: str = ""
    total_record_count: int = 0
    raw_file: FileReference | None = None
    """``FileReference`` to the extract's raw output.

    For the v3 ``SqlApp`` template, this is a single-file ref pointing
    at ``raw/<entity>/records.json``. Other connectors may point this
    at a directory containing multiple raw output files; the activity
    interceptor handles both shapes transparently.

    ``None`` when the extract returned zero rows — preserves the
    'genuine zero-row extract' signal that publish relies on (the
    matching transform then returns count=0 cleanly without spurious
    asset archival).
    """


class TransformInput(ExtractionTaskInput):
    """Input for transform tasks.

    Extends :class:`ExtractionTaskInput` with the ``raw_file``
    reference threaded in by extract tasks via the ``FileReference``
    interceptor handshake. The activity interceptor auto-materialises
    the referenced data onto the transform worker before the
    transform activity runs.

    ``raw_file`` can point at a single file or a directory — the
    interceptor handles both shapes transparently. The v3 ``SqlApp``
    template's per-entity flow uses single-file refs
    (``raw/<entity>/records.json``); a connector with multi-file
    output should point ``raw_file`` at a run-scoped directory
    instead (no contract change needed).

    Connectors implementing a custom ``transform_data`` (the legacy
    v2 activity) may read ``raw_file`` directly; v3's per-entity
    ``transform_*`` tasks consume it through the helper
    ``SqlApp.transform_entity``.

    The legacy ``file_names`` field remains on the schema as a no-op
    placeholder — it was never populated by the SDK and reading it
    has no effect. ``chunk_start`` / ``typename`` are still present
    for v3 consumers that dispatch by entity. See the field-level
    docstrings for the deprecation status of each.
    """

    typename: str = ""
    """**Deprecated** — kept for backward compatibility with existing
    v3 consumers that read ``input.typename`` to dispatch by entity.
    New connectors should infer typename from the activity name or a
    dedicated dispatch field on a connector-specific input subclass.
    """

    file_names: Annotated[list[str], MaxItems(10000)] = Field(default_factory=list)
    """**Deprecated and unused** — retained on the schema as a no-op
    placeholder for backward compatibility.

    Originally a multi-file batch hint that pre-dated the
    ``FileReference`` interceptor. No SDK code path ever populated
    it on the v3 extract → transform handoff, so any
    ``if input.file_names:`` read evaluates against the empty default
    — the branch was a behavioural no-op even before this deprecation
    note. Reading or writing this field has no effect on extract /
    transform behaviour.

    The modern replacement is :attr:`raw_file` — a ``FileReference``
    that can point at either a single file or a run-scoped directory
    of files. The activity interceptor handles both shapes, so
    connectors that need multi-file output should point ``raw_file``
    at a directory rather than adding a new field.

    This field will be removed in a future major version once a
    deprecation window has elapsed.
    """

    chunk_start: int = 0
    """**Deprecated** — chunk-offset hint used by the legacy
    ``file_names``-based batch flow. The v3 ``SqlApp`` per-entity
    flow streams a single ``records.json`` per entity, so this hint
    has no role; iterate raw data through :attr:`raw_file` instead.
    """

    raw_file: FileReference | None = None
    """Durable ``FileReference`` to the matching extract's raw output.

    Set by ``SqlApp.run()`` from the corresponding
    ``ExtractionTaskOutput.raw_file``. The activity interceptor
    downloads (or sidecar-verifies an existing local copy of) the
    referenced object before the transform activity runs, so
    ``input.raw_file.local_path`` always points to verified-fresh
    local data on whichever worker pod ends up running the transform.

    For the v3 ``SqlApp`` template, this is a single-file ref pointing
    at ``raw/<entity>/records.json``. Other connectors may point this
    at a directory of multiple files; the interceptor handles both.
    """


class TransformOutput(Output):
    """Output from the v3 ``transform_*`` tasks.

    Carries the transformed asset output as a ``FileReference`` so
    downstream publish / upload activities consume it via the same
    auto-materialise contract the framework uses for the
    extract → transform handshake.
    """

    typename: str = ""
    total_record_count: int = 0
    chunk_count: int = 0
    transformed_file: FileReference | None = None
    """``FileReference`` to the transformed asset output.

    Ephemeral on return (``is_durable=False``); the activity interceptor
    auto-uploads it after the transform activity finishes and marks it
    durable so downstream tasks can consume it without local-FS coupling.
    ``None`` when the transform processed zero rows.

    For the v3 ``SqlApp`` template, this is a single-file ref pointing
    at ``transformed/<entity>/entities.json``. A connector with
    multi-file transform output (e.g. partitioned writes) should point
    this at a directory instead — the interceptor handles both shapes.
    """
