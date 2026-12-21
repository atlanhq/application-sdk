"""Input/output contract definitions for Apps and tasks.

This module provides base classes for defining typed contracts between
Apps, tasks, and their callers. Using these base classes ensures:

1. Type safety - All inputs/outputs are typed Pydantic models
2. Payload safety - Validated against Temporal's 2MB payload limit
3. Serialization - Works seamlessly with Temporal's pydantic_data_converter
4. Backwards compatibility - Add new fields with defaults, never change signatures

All contracts use ``pydantic.BaseModel``. Temporal serialization is handled
by ``temporalio.contrib.pydantic.pydantic_data_converter``, which uses
``pydantic_core.to_json()`` / ``TypeAdapter.validate_json()`` natively.

**Temporal contracts** — ``Input``, ``Output``, ``HeartbeatDetails``, ``Record``:
    Subclass these to define typed payloads for App ``run()`` methods and
    ``@task``-decorated methods. They serialise through Temporal via
    ``pydantic_data_converter``.

**External boundary types** — handler request/response schemas, pub/sub event
    payloads, and any type whose shape is owned by external consumers (HTTP
    clients, pub/sub subscribers, external config): also ``pydantic.BaseModel``.
    Pydantic gives boundary validation on ingress (``model_validate`` /
    ``model_validate_json``), direct JSON serialization on egress
    (``model_dump_json()``), and automatic OpenAPI schema generation.

    Event types (``contracts/events.py``) belong here even though they may
    transit Temporal. The contract is defined by external pub/sub consumers,
    not the Temporal execution engine, so Pydantic is correct. Call
    ``event.model_dump()`` before passing to Temporal — the resulting dict
    serialises cleanly through the JSON data converter.

    See ``application_sdk/handler/manifest.py`` and
    ``application_sdk/contracts/events.py`` for canonical examples.

Usage:
    from application_sdk.contracts import Input, Output

    class MyAppInput(Input):
        source_path: str
        batch_size: int = 100  # Optional with default

    class MyAppOutput(Output):
        records_processed: int
        status: str

Evolution:
    To add new fields, always provide defaults:

    class MyAppInput(Input):
        source_path: str
        batch_size: int = 100
        # New field - MUST have default for backwards compatibility
        retry_count: int = 3

    Never remove fields or change their types - this breaks running workflows.
"""

import hashlib
import inspect
import math
import posixpath
import re
import sys
import types
import typing
import warnings
from collections.abc import Iterable
from dataclasses import dataclass, fields, is_dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from ipaddress import (
    IPv4Address,
    IPv4Interface,
    IPv4Network,
    IPv6Address,
    IPv6Interface,
    IPv6Network,
)
from pathlib import PurePath
from typing import (
    Annotated,
    Any,
    ClassVar,
    Final,
    Protocol,
    TypeVar,
    Unpack,
    get_args,
    get_origin,
    get_type_hints,
    runtime_checkable,
)

import msgspec
import typing_extensions
from pydantic import (
    AnyUrl,
    BaseModel,
    ConfigDict,
    MongoDsn,
    NatsDsn,
    PostgresDsn,
    SecretBytes,
    SecretStr,
    model_validator,
)
from pydantic_core import PydanticUndefined

from application_sdk import _deprecation
from application_sdk._logging import get_logger
from application_sdk.errors import _legacy_codes
from application_sdk.errors._legacy_codes import ErrorCode
from application_sdk.errors.base import _LegacyErrorCodeMixin, is_secret_name
from application_sdk.errors.leaves import InvalidInputError as _InvalidInputError

__all__ = [
    "canonical_type_str",
    "ContractDeclarationError",
    "ContractMetadata",
    "ContractValidationError",
    "get_contract_fields",
    "has_default",
    "HeartbeatDetails",
    "Input",
    "InputContract",
    "is_backwards_compatible",
    "MaxItems",
    "Output",
    "OutputContract",
    "OutputStatus",
    "PayloadSafetyError",
    "PublishInputMixin",
    "Record",
    "SerializableEnum",
    "validate_is_contract",
    "validate_payload_safety",
]


_logger = get_logger(__name__)


@dataclass(frozen=True)
class MaxItems:
    """Constraint marker indicating maximum collection size.

    Use with Annotated to declare bounded collections in contracts:

        class MyInput(Input):
            settings: Annotated[dict[str, str], MaxItems(100)]
            items: Annotated[list[Record], MaxItems(1000)]

    A design-time declaration: the payload-safety check reads it at
    class-definition time to confirm the collection is bounded. It is not
    enforced when a payload is validated, so a payload that exceeds it but stays
    inside Temporal's payload limit is accepted.
    """

    limit: int
    """Maximum number of items allowed in the collection."""


# =============================================================================
# Serializable Enum Base Class
# =============================================================================


class SerializableEnum(StrEnum):
    """Base class for enums that need to be serialized through Temporal.

    Enums that inherit from this class are automatically JSON serializable
    because they inherit from both ``str`` and ``Enum``. The enum value is used
    as the serialized string representation.

    This solves the "Object of type XEnum is not JSON serializable" error
    that occurs when using regular enums in Temporal activity/workflow payloads.

    Usage:
        class MyStatus(SerializableEnum):
            PENDING = "pending"
            RUNNING = "running"
            COMPLETED = "completed"
            FAILED = "failed"

        class MyOutput(Output):
            status: MyStatus  # Works with Temporal serialization

    The enum values should be strings that match the desired serialized form.
    When deserialized, Temporal will reconstruct the enum from the string value.
    """

    @staticmethod
    def _generate_next_value_(
        name: str, start: int, count: int, last_values: list[str]
    ) -> str:
        """Auto-generate value from name in lowercase.

        This allows defining enums without explicit values:

            class Status(SerializableEnum):
                PENDING = auto()  # value will be "pending"
                RUNNING = auto()  # value will be "running"
        """
        return name.lower()


T = TypeVar("T")


# =============================================================================
# Output status enum
# =============================================================================


class OutputStatus(SerializableEnum):
    """Standard run-result status used on :class:`Output`.

    Set on every Output by default to :data:`OutputStatus.SUCCESS` so the
    field is non-breaking for existing connectors — subclasses can leave
    it alone if their run is unambiguously a pass, or set it to
    ``PARTIAL_SUCCESS`` / ``FAILURE`` when they want to surface a
    coarser-grained outcome alongside whatever domain-specific result
    fields they already return.

    Why an enum (vs. a free string): downstream consumers
    (notifications, retries, billing, post-run wiring) all need a
    closed vocabulary to switch on. A free string would let connectors
    invent ad-hoc states (``"ok"``, ``"warn"``, ``"degraded"``) that
    nothing else can interpret reliably. Additive evolution stays
    available — new statuses get added to this enum, the default
    stays ``SUCCESS``, so existing returners stay correct.

    Members:
        SUCCESS:          The run completed successfully.
        PARTIAL_SUCCESS:  The run completed with some non-fatal issues
                          (e.g. some entities were skipped due to
                          permissions, but the rest succeeded).
        FAILURE:          The run failed.
    """

    SUCCESS = "success"
    PARTIAL_SUCCESS = "partial_success"
    FAILURE = "failure"


# =============================================================================
# Canonical encoding for Input.config_hash()
# =============================================================================

#: Types whose canonical representation depends only on the
#: value, never on the process (no hash seed, no ``id()``), so it is a
#: canonical form. ``SecretStr`` / ``SecretBytes`` render masked: a changed
#: secret leaves the hash alone, which keeps secrets out of the workflow IDs
#: the hash prefixes.
_STR_CANONICAL_TYPES: tuple[type, ...] = (
    PurePath,
    Decimal,
    timedelta,
    AnyUrl,
    # Pydantic's multi-host URLs share only a private base; name them.
    PostgresDsn,
    MongoDsn,
    NatsDsn,
    SecretStr,
    SecretBytes,
    IPv4Address,
    IPv6Address,
    IPv4Network,
    IPv6Network,
    IPv4Interface,
    IPv6Interface,
    bytes,
    bytearray,
)


_NO_CANONICAL_FORM = "has no canonical form"


def _canonical_default(obj: object) -> object:
    """Normalize values before encoding to keep existing config hashes stable.

    A set's iteration order follows the per-process string hash seed, so its
    members are sorted by their own canonical encoding: a total order for any
    member type, including members that do not compare (Enums, mixed types).
    """
    if type(obj) is int and not -(2**63) <= obj < 2**64:
        raise TypeError("Integer exceeds the config hash range")
    if is_dataclass(obj) and not isinstance(obj, type):
        # Sorting applies to mappings, but a dataclass historically retained
        # declaration order. Encode each field canonically before wrapping it.
        record = {
            field.name: msgspec.Raw(_canonical_json(getattr(obj, field.name)))
            for field in fields(obj)
            if not field.name.startswith("_")
        }
        return msgspec.Raw(msgspec.json.encode(record))
    if isinstance(obj, dict):
        return {key: _canonical_default(val) for key, val in obj.items()}
    if isinstance(obj, (tuple, list)):
        return [_canonical_default(item) for item in obj]
    if isinstance(obj, float) and abs(obj) >= 1e16 and math.isfinite(obj):
        # Config hashes historically include the plus sign in positive exponents.
        # Only a finite built-in float's numeric representation can enter Raw.
        return msgspec.Raw(float.__repr__(obj).encode("ascii"))
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, BaseModel):
        return _canonical_default(obj.model_dump())
    if isinstance(obj, set | frozenset):
        return [_canonical_default(item) for item in sorted(obj, key=_canonical_json)]
    if isinstance(obj, _STR_CANONICAL_TYPES):
        return str(obj)
    return obj


def _unsupported_config_value(obj: object) -> object:
    raise TypeError(
        f"a value of type {type(obj).__module__}.{type(obj).__qualname__}"
        f" {_NO_CANONICAL_FORM}; exclude the field via _config_hash_exclude or"
        " declare it with a JSON-native, Enum, BaseModel, set or frozenset type"
    )


def _canonical_json(value: object) -> bytes:
    """Encode ``value`` to bytes that are equal in every process for equal values."""
    return msgspec.json.encode(
        _canonical_default(value), order="sorted", enc_hook=_unsupported_config_value
    )


# =============================================================================
# Base Contract Classes
# =============================================================================


_LOG_SUMMARY_EXCLUDED_SUBSTRINGS: Final = (
    "credential",
    "secret",
    "password",
    "passphrase",
    "token",
    "key",
    "auth",
)
"""Name fragments ``Input._log_summary`` drops on top of ``is_secret_name``.

The substring rule the summary used before FND-5641, plus ``passphrase``.
``is_secret_name`` matches by suffix and keeps lookalikes such as
``object_key`` readable, which is right for a log line but lets ``ssh_key``,
``private_key_passphrase``, ``signing_key`` and ``basic_auth`` through, so the
summary keeps this coarser rule as well."""


def _is_log_summary_excluded_name(name: str) -> bool:
    """Whether ``Input._log_summary`` leaves out a field called ``name``."""
    if is_secret_name(name):
        return True
    lowered = name.lower()
    return any(part in lowered for part in _LOG_SUMMARY_EXCLUDED_SUBSTRINGS)


class Input(BaseModel):
    """Base class for all input contracts (Apps and tasks).

    All App run() methods and task methods must accept exactly one
    parameter that extends this class. This ensures:

    1. Clear contracts between callers and callees
    2. Backwards-compatible evolution via Pydantic fields with defaults
    3. Proper serialization through Temporal

    Example:
        class ExtractInput(Input):
            source_url: str
            max_records: int = 1000

    Config Hash:
        The config_hash() method computes a stable hash of configuration fields,
        useful for identifying equivalent input configurations across runs
        (e.g., for checkpoint storage keys). Extend _config_hash_exclude in
        subclasses to exclude additional volatile/per-run fields.
    """

    # NaN and +/-Infinity travel as JSON ``NaN`` / ``Infinity`` tokens, which
    # pydantic decodes back to the same float. Pydantic's default writes them
    # as ``null``: a ``float`` field then fails to decode on the other side
    # and a ``float | None`` field silently becomes ``None``. This config
    # covers this model's own fields only: a plain ``BaseModel`` nested in it
    # serializes with its own class's config, and the SDK's Temporal payload
    # converter (``execution/_temporal/converter.py``) restores those floats.
    model_config = ConfigDict(ser_json_inf_nan="constants")

    workflow_id: str = ""
    """Temporal workflow ID for the current run.

    Populated by the framework at dispatch time
    (``application_sdk.handler.service`` sets this before the workflow
    starts).  This is the **canonical way** for apps to access the
    workflow ID inside a task — read it from the input parameter rather
    than importing helpers from ``application_sdk.execution._temporal``::

        @task(timeout_seconds=300)
        async def extract(self, input: ExtractInput) -> ExtractOutput:
            wf_id = input.workflow_id   # ← do this
            # not: from application_sdk.execution._temporal.activity_utils
            #      import get_workflow_id

    See the ``atlan-openapi-app`` reference connector for the canonical
    pattern, including how to compose run-scoped object-store paths from
    ``input.workflow_id``.
    """

    correlation_id: str = ""
    """Caller-supplied correlation ID for tracing across systems."""

    app_name: str = ""
    """Per-entrypoint app name stamped into node args by the contract toolkit
    (CNCT-93). Resolved from args at workflow start by the log interceptor and
    kept as a typed field so it survives continue-as-new (model_dump preserves
    it) and does not trip the unknown-key drift validator below. Empty when the
    manifest carries none (older / not-yet-regenerated apps) → the logger falls
    back to ATLAN_APPLICATION_NAME (metric labels are always connector-level;
    see observability/utils.get_metric_labels)."""

    workflow_slug: str = ""
    """AE's slug for the workflow this run belongs to (AUT-1124).

    Stamped into child-workflow args by the Automation Engine at dispatch. The
    only identifier every preflight check shares — a workflow may legitimately
    have no connection — so it is what the preflight-results store is indexed on.
    Declared here rather than left as an extra because ``Input`` does not allow
    extras: an undeclared key is dropped before any reader sees it, and trips
    :meth:`_warn_on_unknown_keys` on every run.

    Empty for a run AE did not dispatch — a local run, an SDR probe, a run started
    by hand — which is a legitimate state and not an error.
    """

    _config_hash_exclude: ClassVar[set[str]] = {
        "workflow_id",
        "correlation_id",
        "app_name",
        "workflow_slug",
    }
    """Fields to exclude from config_hash(). Extend in subclasses to add
    volatile/per-run fields that shouldn't affect checkpoint identity.
    config_hash() unions this set across the full MRO, so subclass entries
    are merged with (not replaced by) base-class exclusions."""

    _unknown_keys_seen: ClassVar[set[tuple[str, tuple[str, ...]]]] = set()
    """Dedup set for the unknown-key warning: at most one log line per
    (subclass name, sorted unknown keys) pair across the process lifetime."""

    @model_validator(mode="before")
    @classmethod
    def _warn_on_unknown_keys(cls, data: object) -> object:
        """Warn when the incoming payload contains keys not declared on the model.

        Pydantic silently drops unknown keys by default. That default masks
        contract drift between the SDK and upstream payload producers (the
        Automation Engine, Heracles, the Kill-Argo native dispatcher, or the
        manifest generator in app-contract-toolkit) — the symptom is an empty
        field at runtime with no trace of why.

        We don't rewrite the payload here. Normalization belongs at the source.
        This validator only emits a one-time ``WARNING`` per (class, extras)
        pair so the drift is visible in logs and the root cause can be fixed
        upstream.

        Kebab-case keys get an extra hint in the log line — they're the
        most common form of drift today (AE payloads built from kebab-case
        UI form field names). See ARUN-527.
        """
        if not isinstance(data, dict):
            return data
        if cls.model_config.get("extra") == "allow":
            return data
        known = {name for name in cls.model_fields}
        known.update(
            field.alias
            for field in cls.model_fields.values()
            if field.alias is not None
        )
        extras = sorted(
            str(k) for k in data if k not in known and not str(k).startswith("_")
        )
        if not extras:
            return data
        seen_key = (cls.__name__, tuple(extras))
        if seen_key in Input._unknown_keys_seen:
            return data
        Input._unknown_keys_seen.add(seen_key)
        kebab = [k for k in extras if "-" in k]
        hint = ""
        if kebab:
            mapped = {k: k.replace("-", "_") for k in kebab}
            hint = (
                f" Kebab-case keys detected — producer likely meant {mapped}."
                " Fix at the source (manifest generator / payload producer),"
                " not in the SDK."
            )
        _logger.warning(
            "Unknown keys in payload for %s, silently dropped by Pydantic: %s.%s",
            cls.__name__,
            extras,
            hint,
        )
        return data

    def _log_summary(self) -> dict[str, Any]:
        """Return a dict of field values safe for logging.

        Excludes:
        - Underscore-prefixed fields
        - Secret-named fields: every name
          :func:`~application_sdk.errors.base.is_secret_name` matches (the
          rule the failure envelope and ``redact_secrets`` use) and every name
          containing one of :data:`_LOG_SUMMARY_EXCLUDED_SUBSTRINGS`. The
          union means a field such as ``ssh_key`` or
          ``private_key_passphrase``, which the name rule lets through, is
          still left out, and the summary never carries a field that either
          rule drops.
        - Truncates long strings (>200 chars) and large lists (show count only)

        The summary judges names only, never values, so it is not safe to
        export to a log sink as-is: a URL with userinfo under a plain name
        passes through. Nothing in the SDK exports it.
        """

        def safe_value(v: object) -> object:
            if isinstance(v, str):
                if len(v) > 200:
                    return f"{v[:100]}...({len(v)} chars)"
                return v
            if isinstance(v, list):
                if len(v) > 5:
                    return [*v[:2], f"({len(v)} total)"]
                return v
            if isinstance(v, dict):
                return f"{{{len(v)} keys}}"
            if isinstance(v, BaseModel):
                if hasattr(v, "_log_summary"):
                    return v._log_summary()
                return f"{{{type(v).__name__}}}"
            return v

        result: dict[str, Any] = {}
        for name in type(self).model_fields:
            if name.startswith("_"):
                continue
            if _is_log_summary_excluded_name(name):
                continue
            result[name] = safe_value(getattr(self, name))
        return result

    def summary(self) -> str | None:
        """Return a human-readable summary for Temporal UI.

        Override in subclasses to provide contextual summaries that appear
        next to activity names in the Temporal event history timeline.

        Returns:
            A short summary string, or None for no summary.
        """
        return None

    def config_hash(self, extra_exclude: set[str] | None = None) -> str:
        """Compute a stable hash of this input's configuration fields.

        Only includes fields whose values DIFFER from their defaults. This
        ensures the hash is stable as the Input class evolves: adding new
        fields with defaults won't change existing hashes.

        Excludes:
        - Underscore-prefixed fields
        - Fields listed in _config_hash_exclude (class variable)
        - Fields in extra_exclude parameter
        - Fields at their default value (key for evolution stability)

        The hash is equal in every process for equal inputs, whatever the
        hash seed: set and frozenset members are sorted by their canonical
        encoding, nested models are hashed through ``model_dump()``, and a few
        non-JSON types with a value-only ``str()`` (paths, ``Decimal``,
        ``timedelta``, URLs, IP addresses, ``bytes``, and ``SecretStr`` /
        ``SecretBytes``, which hash masked) are hashed as that string.

        Returns:
            16-character hex string (64 bits of SHA-256).

        Raises:
            TypeError: A hashed field holds a value with no canonical form
                (an arbitrary class whose ``str()`` may differ per process).
                Exclude the field via ``_config_hash_exclude`` or give it a
                hashable type.
        """

        exclude: set[str] = set()
        for cls in type(self).__mro__:
            exclude |= getattr(cls, "_config_hash_exclude", set())
        if extra_exclude:
            exclude |= extra_exclude

        data: dict[str, Any] = {}
        for name, field_info in type(self).model_fields.items():
            if name in exclude or name.startswith("_"):
                continue
            value = getattr(self, name)
            # Skip fields at their default value (evolution-stable)
            if (
                field_info.default is not PydanticUndefined
                and value == field_info.default
            ):
                continue
            if (
                field_info.default_factory is not None
                and value == field_info.default_factory()  # pyright: ignore[reportCallIssue]
            ):
                continue
            data[name] = value

        try:
            content = _canonical_json(data)
        except (TypeError, msgspec.EncodeError, RecursionError) as exc:
            detail = str(exc) if _NO_CANONICAL_FORM in str(exc) else ""
            raise TypeError(
                f"{type(self).__name__}.config_hash() cannot hash this input"
                + (f": {detail}" if detail else "")
            ) from exc
        return hashlib.sha256(content).hexdigest()[:16]

    def __init_subclass__(
        cls, allow_unbounded_fields: bool = False, **kwargs: Unpack[ConfigDict]
    ) -> None:
        """Validate payload safety when Input subclasses are defined.

        This hook runs at class definition time (import time) and validates
        that the subclass doesn't use types that could exceed Temporal's
        payload limits.

        Args:
            allow_unbounded_fields: Set to True to opt out of payload safety
                validation. Use with caution - large payloads can fail at runtime.
                Example: class MyInput(Input, allow_unbounded_fields=True): ...
            **kwargs: Additional class creation keyword arguments.
        """
        super().__init_subclass__(**kwargs)

        # Store the flag for potential later checks
        if allow_unbounded_fields:
            cls._allow_unbounded_fields = True

        # Validate payload safety, skipping internal framework fields
        validate_payload_safety(cls, skip_fields=set())


class Output(BaseModel):
    """Base class for all output contracts (Apps and tasks).

    All App run() methods and task methods must return exactly one
    instance of a class that extends this class. This ensures:

    1. Clear contracts between callers and callees
    2. Backwards-compatible evolution via Pydantic fields with defaults
    3. Proper serialization through Temporal

    Example:
        class ExtractOutput(Output):
            records_extracted: int
            checkpoint_path: str
            # ``status`` is inherited from Output and defaults to SUCCESS;
            # set it explicitly only to signal partial-success / failure.

    Structured outputs:
        The SDK's OutputInterceptor automatically populates ``metrics`` and
        ``artifacts`` from any ``get_outputs().add_metric()`` /
        ``add_artifact()`` calls made during the workflow or its activities.
        Connector code never needs to set these fields directly.

        On a task's output the two fields carry that task's own outputs back
        to the workflow through Temporal history, so they arrive even when
        the task runs in a different worker process. The interceptor
        overwrites them with exactly what the task collected (``None`` when
        it collected nothing): a task that returns an upstream output
        unchanged does not report the upstream metrics a second time.
    """

    model_config = ConfigDict(ser_json_inf_nan="constants")  # see Input

    status: OutputStatus = OutputStatus.SUCCESS
    """Coarse-grained run outcome — see :class:`OutputStatus`. Defaults to
    ``SUCCESS`` so the field is additive-only for connectors that don't
    override it. Set to ``PARTIAL_SUCCESS`` when some entities were
    skipped or degraded but the run produced usable output; set to
    ``FAILURE`` when the run did not produce usable output."""

    metrics: dict[str, Any] | None = None
    """Metrics collected by the OutputInterceptor (e.g. assets-extracted).
    Populated automatically — do not set manually."""

    artifacts: dict[str, Any] | None = None
    """Artifact references collected by the OutputInterceptor.
    Populated automatically — do not set manually."""

    def __init_subclass__(
        cls, allow_unbounded_fields: bool = False, **kwargs: Unpack[ConfigDict]
    ) -> None:
        """Validate payload safety when Output subclasses are defined.

        This hook runs at class definition time (import time) and validates
        that the subclass doesn't use types that could exceed Temporal's
        payload limits.

        Args:
            allow_unbounded_fields: Set to True to opt out of payload safety
                validation. Use with caution - large payloads can fail at runtime.
                Example: class MyOutput(Output, allow_unbounded_fields=True): ...
            **kwargs: Additional class creation keyword arguments.
        """
        super().__init_subclass__(**kwargs)

        # Store the flag for potential later checks
        if allow_unbounded_fields:
            cls._allow_unbounded_fields = True

        # Skip framework-managed fields (see _OUTPUT_FRAMEWORK_FIELDS).
        validate_payload_safety(cls, skip_fields=set(_OUTPUT_FRAMEWORK_FIELDS))


class HeartbeatDetails(BaseModel):
    """Base class for heartbeat progress contracts.

    Defines the progress state that a long-running task persists
    periodically so Temporal can resume from the last checkpoint on retry.

    Unlike Input/Output (which describe what enters/leaves a task),
    HeartbeatDetails captures internal mid-task progress: position markers
    for resuming and counters for observability.

    Serialization: Temporal serializes these to JSON. On retry, Temporal
    returns them as plain dicts — use self.get_heartbeat_details(cls) to
    reconstruct the typed model automatically.

    Evolution Rules (same as Input/Output):
        ADD new fields with default values
        NEVER remove fields
        NEVER change field types or names

    Example:
        class LoadTypeHeartbeat(HeartbeatDetails):
            chunk_idx: int         # Resume position (required, no default)
            loaded_count: int = 0  # Progress tracking
    """

    model_config = ConfigDict(ser_json_inf_nan="constants")  # see Input


class Record(BaseModel):
    """Base class for domain records passed between Apps.

    Records represent domain data (e.g., products, users, events) that flow
    through pipelines and between Apps. Unlike Input/Output which define
    method contracts, Record defines the structure of domain data.

    All records must have an 'id' field for identification and tracking.

    Example:
        class ProductRecord(Record):
            name: str
            price: float
            category: str
            in_stock: bool = True
    """

    model_config = ConfigDict(ser_json_inf_nan="constants")  # see Input

    id: str
    """Unique identifier for this record."""


# =============================================================================
# Validation and Utilities
# =============================================================================


@dataclass(kw_only=True)
class ContractValidationError(_LegacyErrorCodeMixin, _InvalidInputError):
    """Deprecated: use ``application_sdk.contracts.ContractDeclarationError`` — removed in v4.0."""

    code: ClassVar[str] = "INVALID_INPUT_CONTRACT_VALIDATION"
    _STR_FIELDS: ClassVar[tuple[tuple[str, str], ...]] = (
        ("contract_type", "contract_type"),
        ("field_name", "field"),
        ("expected_type", "expected"),
        ("actual_type", "actual"),
    )
    contract_type: str | None = None
    field_name: str | None = None
    expected_type: str | None = None
    actual_type: str | None = None

    def __init__(
        self,
        message: str,
        *,
        contract_type: str | None = None,
        field_name: str | None = None,
        expected_type: str | None = None,
        actual_type: str | None = None,
        error_code: ErrorCode | None = None,
    ) -> None:
        warnings.warn(
            "ContractValidationError is deprecated; use application_sdk.contracts.ContractDeclarationError "
            "— will be removed in v4.0",
            DeprecationWarning,
            stacklevel=2,
        )
        _InvalidInputError.__init__(self, message=message)
        self.contract_type = contract_type
        self.field_name = field_name
        self.expected_type = expected_type
        self.actual_type = actual_type
        self._set_legacy_error_code(error_code)


@dataclass(kw_only=True)
class ContractDeclarationError(ContractValidationError):
    """A class used as a contract is not one, or declares a field it may not.

    Raised at decoration or class-definition time. It subclasses the deprecated
    ``ContractValidationError`` only until v4.0, so
    ``except ContractValidationError:`` clauses keep matching what the SDK
    raises; constructing it does not warn. v4.0 deletes
    ``ContractValidationError`` and re-bases this class onto
    ``InvalidInputError``.
    """

    code: ClassVar[str] = "INVALID_INPUT_CONTRACT_VALIDATION"
    contract_type: str | None = None
    field_name: str | None = None
    expected_type: str | None = None
    actual_type: str | None = None


@dataclass(kw_only=True)
class PayloadSafetyError(ContractDeclarationError):
    """Raised when a contract field uses a type that risks exceeding payload limits.

    Temporal has a 2MB payload limit for workflow/activity inputs and outputs.
    This error is raised at class definition time when a field uses a type that
    could grow unbounded and potentially exceed this limit.

    Forbidden types:
    - bytes/bytearray: Binary data should use FileReference
    - list[T] without MaxItems: Unbounded lists can grow arbitrarily
    - dict[K, V] without MaxItems: Unbounded dicts can grow arbitrarily
    - Any other variable-size collection without MaxItems: set[T], frozenset[T],
      tuple[T, ...], Sequence[T], Mapping[K, V], deque[T] and the like. A
      fixed-arity tuple[A, B] is bounded by its shape and allowed.
    - Any: Cannot validate size constraints

    To fix:
    - Use FileReference for large/binary data
    - Use Annotated[list[T], MaxItems(N)] for bounded lists
    - Use Annotated[dict[K, V], MaxItems(N)] for bounded dicts
    - Use Annotated[set[T], MaxItems(N)] (and likewise) for any other collection
    - Use allow_unbounded_fields=True class keyword to opt out (use with caution)
    """

    code: ClassVar[str] = "INVALID_INPUT_PAYLOAD_SAFETY"
    #: Why the field's type is unsafe. ``field_type`` stays a plain attribute:
    #: a ``type`` object is not a wire value, so it must not become evidence.
    reason: str | None = None

    def __init__(
        self, cls_name: str, field_name: str, field_type: type, reason: str
    ) -> None:
        message = (
            f"Field '{field_name}' in {cls_name} uses unsafe type {field_type}. "
            f"{reason}\n\n"
            f"To fix:\n"
            f"  - Use FileReference for large/binary data\n"
            f"  - Use Annotated[list[T], MaxItems(N)] for bounded lists\n"
            f"  - Use Annotated[dict[K,V], MaxItems(N)] for bounded dicts\n"
            f"  - Use Annotated[set[T], MaxItems(N)] (and likewise) for any other collection\n"
            f"  - Use allow_unbounded_fields=True class keyword to opt out (use with caution)"
        )
        # Skip ContractValidationError's warning __init__; call the categorical
        # leaf directly.
        _InvalidInputError.__init__(self, message=message)
        self.contract_type = cls_name
        self.field_name = field_name
        self.expected_type: str | None = None
        self.actual_type: str | None = None
        self.field_type = field_type
        self.reason = reason


# =============================================================================
# Payload Safety Validation
# =============================================================================


#: Modules whose classes, used bare, are collections payload safety must bound.
_COLLECTION_MODULES = frozenset({"builtins", "collections", "collections.abc"})
#: Bare ``dict`` and ``list`` were accepted before every other collection was
#: checked, and fleet contracts still declare them, so they stay accepted until
#: those contracts are typed. Their ``typing`` aliases are refused (by origin).
_BARE_ACCEPTED: tuple[type, ...] = (dict, list)


def _collection_kind(field_type: object) -> str | None:
    """Name of the variable-size collection *field_type* is, or ``None``.

    Fails closed: any parameterised iterable class counts (``dict``, ``list``,
    ``set``, ``frozenset``, ``deque``, the ``collections.abc`` ``Sequence`` /
    ``Set`` / ``Mapping`` families), so retyping a ``list[str]`` as ``set[str]``
    or ``Sequence[str]`` does not get past the bound. ``str`` and ``bytes`` are
    not collections here, and a fixed-arity ``tuple[A, B]`` is bounded by its
    shape; only the variadic ``tuple[T, ...]`` needs ``MaxItems``.

    An unparameterised collection class (``set``, ``deque``,
    ``collections.abc.Sequence``) counts too, as its ``typing`` alias
    (``typing.Set``) already does through its origin; bare ``dict`` and
    ``list`` are the exception, see ``_BARE_ACCEPTED``.
    """
    origin = get_origin(field_type)
    if (
        origin is None
        and isinstance(field_type, type)
        and field_type.__module__ in _COLLECTION_MODULES
        and field_type not in _BARE_ACCEPTED
    ):
        origin = field_type
    if (
        not isinstance(origin, type)
        or not issubclass(origin, Iterable)
        or issubclass(origin, (str, bytes, bytearray))
    ):
        return None
    # Bare ``tuple`` and ``typing.Tuple`` mean ``tuple[Any, ...]``; ``tuple[()]``
    # also has no args but is fixed at zero items.
    variadic = field_type in (tuple, typing.Tuple) or Ellipsis in get_args(field_type)  # noqa: UP006 — the bare alias, compared by identity
    if origin is tuple and not variadic:
        return None
    return origin.__name__


def _is_unbounded_collection(field_type: object) -> str | None:
    """Kind of the unbounded collection *field_type* is (no ``MaxItems``), or ``None``."""
    if get_origin(field_type) is Annotated:
        args = get_args(field_type)
        if any(isinstance(arg, MaxItems) for arg in args[1:]):
            return None
        # Annotated but no MaxItems - check the inner type
        return _is_unbounded_collection(args[0]) if args else None
    return _collection_kind(field_type)


_TYPE_ALIAS_TYPES: tuple[type, ...] = tuple(
    {
        t
        for t in (
            getattr(typing, "TypeAliasType", None),
            getattr(typing_extensions, "TypeAliasType", None),
        )
        if t is not None
    }
)


def _resolve_alias_reference(ref: str, namespace: dict[str, Any]) -> object:
    """Resolve a quoted name inside a type alias's value, or ``None``.

    ``list["UnsafeMap"]`` keeps the name as a plain string and ``List["UnsafeMap"]``
    as a ``ForwardRef``; either way the alias's own module is where the name
    lives. Only plain and dotted names are looked up, never evaluated.
    """
    head, *rest = ref.strip().split(".")
    obj = namespace.get(head)
    for part in rest:
        obj = getattr(obj, part, None)
    return obj


def _is_type_arg(arg: object) -> bool:
    """Whether a generic's argument is a type to check, not a constraint value."""
    return (
        isinstance(arg, (type, str, typing.ForwardRef, *_TYPE_ALIAS_TYPES))
        or get_origin(arg) is not None
    )


#: Output fields the OutputInterceptor fills, not user code; bounded in practice
#: (a handful of metric key-value pairs per workflow), so the check skips them.
_OUTPUT_FRAMEWORK_FIELDS = frozenset({"metrics", "artifacts"})


def _is_nested_model(field_type: object) -> typing_extensions.TypeIs[type]:
    """Whether *field_type* is a model whose own fields reach the payload."""
    return isinstance(field_type, type) and (
        issubclass(field_type, BaseModel) or is_dataclass(field_type)
    )


def _raw_annotations(klass: type) -> dict[str, object]:
    """The annotations *klass* itself declares, unevaluated where they cannot be.

    From 3.14 annotations are evaluated lazily, so one naming a class not yet
    defined is read as a ``ForwardRef``; before 3.14 such an annotation can only
    exist as a string, which is stored as written.
    """
    if sys.version_info >= (3, 14):
        import annotationlib  # noqa: PLC0415 — stdlib only from 3.14

        return dict(
            annotationlib.get_annotations(klass, format=annotationlib.Format.FORWARDREF)
        )
    return dict(inspect.get_annotations(klass))


def _field_type_hints(cls: type) -> dict[str, object]:
    """The resolved field annotations of *cls*, inherited ones included.

    ``get_type_hints`` resolves all of them or raises on the first forward
    reference it cannot resolve yet, which can happen during module
    initialisation. Rather than skip the whole class then, each annotation is
    resolved on its own: only the field whose type is not known yet is left
    out, so an unsafe sibling is still checked.
    """
    # include_extras=True preserves Annotated metadata (like MaxItems)
    try:
        return get_type_hints(cls, include_extras=True)
    except NameError as exc:
        _logger.debug(
            "Resolving %s field annotations one at a time: %s", cls.__qualname__, exc
        )
        return _field_type_hints_one_at_a_time(cls)


def _field_type_hints_one_at_a_time(cls: type) -> dict[str, object]:
    """``_field_type_hints`` for a class with an unresolvable forward reference."""
    hints: dict[str, object] = {}
    for klass in reversed(cls.__mro__):
        module = sys.modules.get(klass.__module__)
        globalns = dict(vars(module)) if module is not None else {}
        for name, annotation in _raw_annotations(klass).items():
            # One annotation at a time, through get_type_hints so it resolves
            # exactly as it would for the whole class.
            shim = type("_OneAnnotation", (), {"__annotations__": {name: annotation}})
            try:
                hints[name] = get_type_hints(
                    shim,
                    globalns=globalns,
                    localns=dict(vars(klass)),
                    include_extras=True,
                )[name]
            except NameError as exc:
                # Not defined yet during module initialisation: the field's type
                # is unknown, so it is skipped; its siblings are still checked.
                _logger.debug(
                    "Skipping %s.%s in payload safety, unresolved: %s",
                    cls.__qualname__,
                    name,
                    exc,
                )
                hints.pop(name, None)
    return hints


def _first_unsafe_field(
    cls: type, skip: frozenset[str] | set[str], seen: frozenset[int]
) -> tuple[str, object, str] | None:
    """The first field of *cls* whose type is unsafe, as (name, type, reason).

    ``None`` when every field it can resolve is safe. A field whose forward
    reference cannot be resolved yet is skipped (see ``_field_type_hints``).
    """
    for field_name, field_type in _field_type_hints(cls).items():
        # Skip internal fields, explicitly skipped fields, Pydantic internals, and
        # ClassVars (class-level constants, never part of the serialized payload).
        if (
            field_name in skip
            or field_name.startswith("_")
            or field_name.startswith("model_")
            or get_origin(field_type) is ClassVar
        ):
            continue
        is_forbidden, reason = _is_forbidden_type(field_type, seen)
        if is_forbidden:
            return field_name, field_type, reason
    return None


def _is_forbidden_nested_model(model: type, seen: frozenset[int]) -> tuple[bool, str]:
    """Check the fields of a ``BaseModel`` or dataclass used as a field type.

    Its fields reach the payload as much as the contract's own do, so wrapping
    an unbounded ``list[str]`` in a sub-model must not get it past the check.
    A model already under check (a recursive model) adds nothing new; one that
    declared ``allow_unbounded_fields=True`` made that choice for its own fields.

    Like the rest of the check, this reads declared annotations. It bounds the
    shape of a field, not the size of a value: a long string, the extras of an
    ``extra="allow"`` model and the contents of an opted-out model are bounded
    only by Temporal's payload limit, which fails the task with
    ``PayloadsTooLarge`` (made non-retryable in ``execution.retry``).
    """
    if id(model) in seen or getattr(model, "_allow_unbounded_fields", False):
        return False, ""
    skip = _OUTPUT_FRAMEWORK_FIELDS if issubclass(model, Output) else frozenset()
    found = _first_unsafe_field(model, skip, seen | {id(model)})
    if found is None:
        return False, ""
    field_name, _, reason = found
    return True, f"Field '{field_name}' of nested model {model.__name__}: {reason}"


def _is_forbidden_type(
    field_type: object,
    _seen: frozenset[int] = frozenset(),
    _namespace: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """Check if a type is forbidden in contracts.

    Args:
        field_type: The type to check.
        _seen: ids of the type aliases and nested models already being checked,
            so a recursive alias (``TreeSelection``) or model is checked once
            rather than forever.
        _namespace: globals of the module that defined the alias being checked,
            used to resolve quoted references inside its value.

    Returns:
        Tuple of (is_forbidden, reason string).
    """
    # A type alias (``TypeAliasType`` or a 3.12 ``type X = ...`` statement) has no
    # origin and is not a class, so without unwrapping it every check below skips
    # it and an alias over ``Any`` or an unbounded dict would pass. A recursive
    # reference back to an alias already under check adds nothing new.
    if isinstance(field_type, _TYPE_ALIAS_TYPES):
        if id(field_type) in _seen:
            return False, ""
        module = sys.modules.get(getattr(field_type, "__module__", "") or "")
        return _is_forbidden_type(
            # The alias classes are not typed as having it; both define it.
            getattr(field_type, "__value__"),
            _seen | {id(field_type)},
            vars(module) if module is not None else _namespace,
        )

    # A quoted reference inside an alias (``list["UnsafeMap"]``) has no origin
    # either, so it used to be skipped and the type it names went unchecked.
    # Resolve it against the alias's module. One that cannot be resolved yet is
    # skipped, matching validate_payload_safety's NameError policy for forward
    # references during module initialisation.
    if isinstance(field_type, (str, typing.ForwardRef)):
        name = (
            field_type.__forward_arg__
            if isinstance(field_type, typing.ForwardRef)
            else field_type
        )
        resolved = _resolve_alias_reference(name, _namespace or {})
        if resolved is None:
            return False, ""
        return _is_forbidden_type(resolved, _seen, _namespace)

    # A BaseModel or dataclass field type: check the fields inside it.
    if _is_nested_model(field_type):
        return _is_forbidden_nested_model(field_type, _seen)

    origin = get_origin(field_type)

    # Check for Any
    if field_type is Any:
        return True, "Any type cannot be validated and may contain unbounded data"

    # Check for bytes/bytearray
    if field_type in (bytes, bytearray):
        return True, "Binary data should use FileReference instead"
    if origin in (bytes, bytearray):
        return True, "Binary data should use FileReference instead"

    # Check for unbounded collections (handles both plain and Annotated types)
    kind = _is_unbounded_collection(field_type)
    if kind is not None:
        return True, f"Unbounded {kind} may exceed payload limits"

    # For Annotated types, we already handled the collection bounds check above.
    # If we get here, the Annotated type has MaxItems so the collection is bounded.
    # We need to check the TYPE ARGS of the inner collection for forbidden types,
    # but NOT re-check if the inner collection itself is unbounded.
    if origin is Annotated:
        args = get_args(field_type)
        if args:
            # First arg is the actual type (e.g., list[dict[str, Any]])
            inner_type = args[0]
            # For bounded collections (any collection with MaxItems), check their type args
            if _collection_kind(inner_type) is not None:
                inner_args = get_args(inner_type)
                for arg in inner_args:
                    if _is_type_arg(arg):
                        is_forbidden, reason = _is_forbidden_type(
                            arg, _seen, _namespace
                        )
                        if is_forbidden:
                            return True, reason
            else:
                # For other Annotated types, recurse normally
                return _is_forbidden_type(inner_type, _seen, _namespace)
        return False, ""

    # A parameterised generic dataclass (``Envelope[int]``) is an alias, not a
    # class, so the nested-model check above misses it: check its origin's
    # fields. A field typed by a type variable is left to the argument check
    # below, which refuses an unsafe argument wherever it is used.
    if origin is not None and _is_nested_model(origin):
        is_forbidden, reason = _is_forbidden_nested_model(origin, _seen)
        if is_forbidden:
            return True, reason

    # Recursively check generic args (e.g., list[dict[str, Any]]). Literal's
    # args are values, not types, even when they are strings.
    if origin is not None and origin is not typing.Literal:
        args = get_args(field_type)
        for arg in args:
            # Skip non-type args (like constraint instances)
            if _is_type_arg(arg):
                is_forbidden, reason = _is_forbidden_type(arg, _seen, _namespace)
                if is_forbidden:
                    return True, reason

    return False, ""


def validate_payload_safety(cls: type, *, skip_fields: set[str] | None = None) -> None:
    """Validate that all fields in a contract use payload-safe types.

    This function checks each field in a Pydantic model (or dataclass) for types
    that could potentially exceed Temporal's 2MB payload limit.

    Args:
        cls: The contract class to validate.
        skip_fields: Field names to skip (for internal framework fields).

    Raises:
        PayloadSafetyError: If any field uses an unsafe type.
    """
    # Check for opt-out decorator
    if getattr(cls, "_allow_unbounded_fields", False):
        return

    # A field typed as the contract itself is checked by this same pass.
    found = _first_unsafe_field(cls, skip_fields or set(), frozenset({id(cls)}))
    if found is not None:
        field_name, field_type, reason = found
        # field_type is any annotation, not only a class; the error only shows it.
        raise PayloadSafetyError(cls.__name__, field_name, field_type, reason)  # pyright: ignore[reportArgumentType]


class PublishInputMixin(BaseModel):
    """Mixin for apps whose workflow output feeds the Publish App.

    The Automation Engine reads these fields via JSONPath
    (``$.extract.outputs.*``) to pass to the Publish App. Apps that
    include a ``publish`` step in their AE manifest should use this
    as a mixin alongside their own output fields.

    ``publish_state_prefix``, ``staging_data_prefix``, and ``current_state_prefix``
    are auto-derived from ``connection_qualified_name`` via a model validator.
    Apps only need to set ``connection_qualified_name`` and ``transformed_data_prefix``.

    Example::

        class MyWorkflowOutput(PublishInputMixin, allow_unbounded_fields=True):
            custom_field: str = ""

        return MyWorkflowOutput(
            connection_qualified_name="default/snowflake/123",
            transformed_data_prefix="artifacts/.../transformed",
        )
    """

    PUBLISH_STATE_PREFIX_TEMPLATE: ClassVar[str] = (
        "persistent-artifacts/apps/atlan-publish-app/state"
        "/{connection_qn}/publish-state"
    )
    STAGING_DATA_PREFIX_TEMPLATE: ClassVar[str] = (
        "persistent-artifacts/apps/atlan-publish-app/state/{connection_qn}"
    )
    CURRENT_STATE_PREFIX_TEMPLATE: ClassVar[str] = (
        "argo-artifacts/{connection_qn}/current-state"
    )
    _SAFE_CONNECTION_QN_RE: ClassVar[re.Pattern[str]] = re.compile(
        r"\A(?!.*(?:^|/)\.\.)(?!.*\.\./)[a-zA-Z0-9/_\-\.]+\Z"
    )

    # ── Input fields (used to derive output fields) ────────────────
    output_path: str = ""
    """SDK output path. Used to derive ``transformed_data_prefix``."""

    output_prefix: str = ""
    """Prefix to strip from ``output_path`` before deriving transformed prefix."""

    # ── Output fields (read by AE via JSONPath) ──────────────────
    transformed_data_prefix: str = ""
    """Object-store-relative path to transformed data files."""

    fetch_failures_path: str = ""
    """Object-store key of the run's merged ``fetch-failures.ndjson``.

    Set by the framework on the workflow result to where
    ``merge_fetch_failures`` writes, whatever ``output_path`` is. The file
    exists only when the run recorded fetch failures."""

    fetch_failure_count: int = -1
    """The run's ``fetch-failures`` metric, set by the framework on the
    workflow result (0 when none). ``-1`` means unknown (not set)."""

    connection_qualified_name: str = ""
    """Qualified name of the Atlan connection."""

    publish_state_prefix: str = ""
    """Auto-derived from ``connection_qualified_name`` if not set."""

    staging_data_prefix: str = ""
    """Auto-derived from ``connection_qualified_name`` if not set.
    Same as ``publish_state_prefix`` but only up to the connection QN
    (without the ``/publish-state`` suffix)."""

    current_state_prefix: str = ""
    """Auto-derived from ``connection_qualified_name`` if not set."""

    @model_validator(mode="after")
    def _derive_publish_paths(self) -> "PublishInputMixin":
        """Auto-derive all publish-related paths."""
        # Auto-resolve output_path from Temporal context if not set
        if not self.output_path:
            try:
                from temporalio import (  # noqa: PLC0415 — defensive: try/except wraps "not in Temporal context"
                    workflow as _wf,
                )

                from application_sdk.app.registry import (  # noqa: PLC0415 — deferred to avoid circular import (registry imports from this module)
                    AppRegistry,
                )
                from application_sdk.constants import (  # noqa: PLC0415 — co-located with temporalio import in same try block
                    _run_prefix,
                )

                self.output_path = _run_prefix(
                    AppRegistry.resolve_running_app_name(),
                    _wf.info().workflow_id,
                    _wf.info().run_id,
                )
            # conformance: ignore[E002,E008] api-only install has no Temporal (any missing module here meant "not a workflow context" before the split too, via the broad swallow below); output_path stays empty by design
            except ModuleNotFoundError:  # see above
                # The api distribution ships no Temporal: never a workflow
                # context, so output_path stays empty -- the same outcome as the
                # broad swallow below, which caught this before the split.
                # (Named separately only so check_api_surface sees the lazy
                # worker-only imports above as guarded.)
                pass
            # conformance: ignore[E002,E004] probe to detect Temporal workflow context; swallow is intentional, output_path stays empty by design
            except Exception:  # noqa: S110, BLE001 — not in a Temporal workflow context; output_path stays empty by design
                pass

        # Derive transformed_data_prefix from output_path
        if not self.transformed_data_prefix and self.output_path:
            relative = self.output_path
            if self.output_prefix and relative.startswith(self.output_prefix):
                relative = relative[len(self.output_prefix) :].lstrip("/")
            result = posixpath.normpath(f"{relative}/transformed")
            if not result.startswith("..") and not result.startswith("/"):
                self.transformed_data_prefix = result

        # Derive state prefixes from connection_qualified_name
        cqn = self.connection_qualified_name
        if not cqn or not self._SAFE_CONNECTION_QN_RE.match(cqn):
            return self
        if not self.publish_state_prefix:
            self.publish_state_prefix = self.PUBLISH_STATE_PREFIX_TEMPLATE.format(
                connection_qn=cqn
            )
        if not self.staging_data_prefix:
            self.staging_data_prefix = self.STAGING_DATA_PREFIX_TEMPLATE.format(
                connection_qn=cqn
            )
        if not self.current_state_prefix:
            self.current_state_prefix = self.CURRENT_STATE_PREFIX_TEMPLATE.format(
                connection_qn=cqn
            )
        return self


@runtime_checkable
class InputContract(Protocol):
    """Protocol marker for App input contracts.

    All App inputs should be BaseModel subclasses. This protocol ensures
    they can be validated and serialized.
    """


@runtime_checkable
class OutputContract(Protocol):
    """Protocol marker for App output contracts.

    All App outputs should be BaseModel subclasses. This protocol ensures
    they can be validated and serialized.
    """


def validate_is_contract(cls: type, context: str = "contract") -> None:
    """Validate that a class is an Input, Output, HeartbeatDetails, or Record subclass.

    Args:
        cls: The class to validate.
        context: Description for error messages.

    Raises:
        ContractDeclarationError: If cls is not a contract base class subclass.
    """
    if not (
        isinstance(cls, type)
        and issubclass(cls, (Input, Output, HeartbeatDetails, Record))
    ):
        got = cls.__name__ if isinstance(cls, type) else f"a {type(cls).__name__} value"
        raise ContractDeclarationError(
            message=f"{context} must be a contract class (Input/Output/HeartbeatDetails/Record), "
            f"got {got}",
            contract_type=context,
        )


def get_contract_fields(cls: type) -> dict[str, type]:
    """Get the fields and their types from a contract class.

    Args:
        cls: A contract type (Input/Output/HeartbeatDetails/Record subclass).

    Returns:
        Dictionary mapping field names to their types.

    Raises:
        ContractDeclarationError: If cls is not a contract class.
    """
    validate_is_contract(cls)
    hints = get_type_hints(cls)
    return {name: hints.get(name, Any) for name in cls.model_fields}


def has_default(cls: type, field_name: str) -> bool:
    """Check if a contract field has a default value.

    Args:
        cls: A contract type.
        field_name: Name of the field to check.

    Returns:
        True if the field has a default value.
    """
    validate_is_contract(cls)
    field_info = cls.model_fields.get(field_name)
    if field_info is None:
        return False
    return not field_info.is_required()


# ── Canonical type strings ────────────────────────────────────────────────────

#: Typing aliases rendered as their builtin generic.
_ALIAS_MAP: dict[str, str] = {
    "List": "list",
    "Dict": "dict",
    "Tuple": "tuple",
    "Set": "set",
    "FrozenSet": "frozenset",
    "Type": "type",
}


def _canonical_union(arms: Iterable[object]) -> str:
    """Render union *arms* as one ``|`` chain: arms sorted, deduplicated, ``None`` last.

    A union is a set: ``Union[int, str]`` and ``Union[str, int]`` accept the
    same payloads, so arm order must not reach the canonical string. The
    conformance suite's AST canonicaliser (``_normalize_type_node`` behind
    B005/B006) applies the same rule; a parity test pins the two together.
    """
    rendered = {canonical_type_str(arm) for arm in arms}
    has_none = "None" in rendered
    parts = sorted(rendered - {"None"})
    if has_none:
        parts.append("None")
    return " | ".join(parts)


def canonical_type_str(tp: object) -> str:
    """Return a normalized string representation of a type annotation.

    Normalizations applied:
    - ``Optional[X]`` / ``X | None`` → ``X | None``
    - ``Union[Y, X]`` / ``Y | X`` → ``X | Y`` (arms sorted, deduplicated,
      ``None`` last)
    - ``List[X]`` → ``list[X]``, ``Dict[K, V]`` → ``dict[K, V]``, etc.
    - ``Annotated[X, ...]`` → ``X`` (metadata stripped)
    - ``typing.Any`` → ``Any``

    Two annotations that accept the same payloads produce the same string, so
    comparing these strings is a backwards-compatibility check. It matches the
    conformance suite's B005/B006 canonical form for the same annotation.
    """
    origin = get_origin(tp)
    args = get_args(tp)

    # Annotated[X, ...] — strip metadata, recurse on X
    if origin is Annotated:
        return canonical_type_str(args[0])

    # Union / Optional / PEP 604 union
    if origin is typing.Union or isinstance(tp, types.UnionType):
        return _canonical_union(args)

    # Literal['a', 1] — the arguments are values, not types
    if origin is typing.Literal:
        return f"Literal[{', '.join(repr(a) for a in args)}]"

    # Generic aliases: list[X], dict[K, V], etc.
    if origin is not None:
        origin_name = getattr(origin, "__name__", None) or str(origin)
        origin_name = _ALIAS_MAP.get(origin_name, origin_name)
        if args:
            return f"{origin_name}[{', '.join(canonical_type_str(a) for a in args)}]"
        return origin_name

    # Plain type
    if isinstance(tp, type):
        if tp is type(None):
            return "None"
        return tp.__name__

    if tp is None:
        return "None"

    # tuple[X, ...] — the source spelling, as the AST canonicaliser renders it
    if tp is Ellipsis:
        return "..."

    # typing.Any and similar singletons
    if tp is Any:
        return "Any"

    # Fallback: string representation
    raw = str(tp)
    # Replace legacy typing aliases in the raw string
    for old, new in _ALIAS_MAP.items():
        raw = raw.replace(f"typing.{old}[", f"{new}[")
    return raw


# ── Backwards compatibility ───────────────────────────────────────────────────


def _named_classes(tp: object) -> frozenset[str]:
    """The fully qualified name of every class *tp* names, at any depth.

    :func:`canonical_type_str` renders a class by its bare ``__name__`` (the
    form the AST ledger can see), so ``old.Status`` and ``new.Status`` — two
    enums with different values — render alike. The compatibility check
    compares these identities as well, so a same-named replacement class is
    still a type change. Typing aliases and ``Literal`` values carry no class.
    """
    origin = get_origin(tp)
    if origin is Annotated:
        return _named_classes(get_args(tp)[0])
    if origin is typing.Literal:
        return frozenset()
    if isinstance(tp, type) and origin is None and tp is not type(None):
        return frozenset({f"{tp.__module__}.{tp.__qualname__}"})
    named: frozenset[str] = frozenset()
    for arg in get_args(tp):
        named |= _named_classes(arg)
    return named


def _incompatibilities(old_cls: type, new_cls: type) -> list[tuple[str, str]]:
    """Every ``(field, reason)`` that makes *new_cls* break *old_cls* payloads.

    The one implementation behind
    :func:`application_sdk.contracts.compat.check_backwards_compatible` and
    :func:`is_backwards_compatible` (itself on its way out). Types compare by
    :func:`canonical_type_str`, so spelling changes that accept the same
    payloads (``Optional[str]`` → ``str | None``, ``Union[int, str]`` →
    ``Union[str, int]``, ``Annotated[List[int], ...]`` → ``list[int]``) are not
    reported.

    Raises:
        ContractDeclarationError: If either class is not a contract class.
    """
    validate_is_contract(old_cls, "old contract")
    validate_is_contract(new_cls, "new contract")

    old_fields = get_contract_fields(old_cls)
    new_fields = get_contract_fields(new_cls)
    issues: list[tuple[str, str]] = []

    for name, old_tp in old_fields.items():
        if name not in new_fields:
            issues.append((name, "field was removed"))
            continue
        new_tp = new_fields[name]
        old_canon = canonical_type_str(old_tp)
        new_canon = canonical_type_str(new_tp)
        if old_canon != new_canon:
            issues.append((name, f"type changed from '{old_canon}' to '{new_canon}'"))
            continue
        old_classes, new_classes = _named_classes(old_tp), _named_classes(new_tp)
        if old_classes != new_classes:
            issues.append(
                (
                    name,
                    f"type '{old_canon}' now names a different class: "
                    f"{', '.join(sorted(old_classes - new_classes))} -> "
                    f"{', '.join(sorted(new_classes - old_classes))}",
                )
            )

    for name in new_fields:
        if has_default(new_cls, name):
            continue
        if name not in old_fields:
            issues.append(
                (
                    name,
                    "new required field (no default value) would break old callers",
                )
            )
        elif has_default(old_cls, name):
            issues.append(
                (
                    name,
                    "field lost its default and is now required, which would "
                    "break old callers that leave it out",
                )
            )

    return issues


@_deprecation.deprecated(
    "is_backwards_compatible is deprecated; use "
    "application_sdk.contracts.compat.check_backwards_compatible, which returns "
    "structured Incompatibility records, or assert_backwards_compatible in "
    "tests. Will be removed in v4.0.0."
)
def is_backwards_compatible(old_cls: type, new_cls: type) -> tuple[bool, list[str]]:
    """Check if a new contract version is backwards compatible with the old.

    .. deprecated:: 3.60
        Use :func:`application_sdk.contracts.compat.check_backwards_compatible`.
        Will be removed in v4.0.0.

    Backwards compatibility rules:
    - All fields from old must exist in new with the same canonical type
    - New fields must have default values
    - Fields with a default in old must keep one in new

    Args:
        old_cls: The previous contract version.
        new_cls: The new contract version.

    Returns:
        Tuple of (is_compatible, list of incompatibility reasons).
    """
    issues = [
        f"Field '{name}': {reason}"
        for name, reason in _incompatibilities(old_cls, new_cls)
    ]
    return len(issues) == 0, issues


class ContractMetadata(BaseModel, frozen=True):
    """Metadata about a contract for registration and discovery."""

    name: str
    version: str
    cls: type
    is_input: bool

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    # Reserved for future schema evolution tracking
    schema_hash: str | None = None
    deprecated: bool = False
    deprecation_message: str | None = None


#: The AAF-* constants this module imported before FND-4299, kept importable
#: from here with a warning until v4.0.0. Literal per entry: the surface gate
#: and gen-deprecations read this table statically.
_DEPRECATED_CONSTANTS: dict[str, tuple[str, str]] = {
    "CONTRACT_VALIDATION": (
        "the code ClassVar of a typed application_sdk.errors.AppError subclass",
        "AAF-* codes are a second error vocabulary beside code",
    ),
    "PAYLOAD_SAFETY": (
        "the code ClassVar of a typed application_sdk.errors.AppError subclass",
        "AAF-* codes are a second error vocabulary beside code",
    ),
}

__getattr__ = _deprecation.deprecated_module_getattr(
    __name__,
    _DEPRECATED_CONSTANTS,
    remove_in="4.0.0",
    resolve=lambda name: getattr(_legacy_codes, name),
)
