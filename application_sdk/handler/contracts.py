"""Typed contracts for Handler operations.

Provides Pydantic models for the three core handler operations:
- Authentication (test_auth)
- Preflight checks (preflight_check)
- Metadata discovery (fetch_metadata)

plus the optional warmup probe that gates compute-dependent preflight checks
(warmup).

Plus supporting types for credentials, log streaming, and file uploads.

These are HTTP boundary types — Pydantic BaseModel gives boundary validation
on ingress (``model_validate``), direct JSON serialization on egress
(``model_dump``), and automatic OpenAPI schema generation.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection
from typing import TYPE_CHECKING, Any, ClassVar

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)
from pydantic.alias_generators import to_camel

from application_sdk import _deprecation
from application_sdk._logging import get_logger
from application_sdk.common._json_text import ascii_json_text
from application_sdk.contracts.base import SerializableEnum
from application_sdk.credentials.extra import parse_credentials_extra
from application_sdk.credentials.spec import AgentCredentialSpec as _AgentCredentialSpec
from application_sdk.errors.base import AppError, sanitize_cause_repr
from application_sdk.errors.leaves import InternalError
from application_sdk.errors.wire import FailureDetails

__all__ = [
    "ALL_CHECK_TIERS",
    "AUTH_STATUS_HTTP_CODES",
    "UNVERIFIABLE_CHECK_NAME",
    "AgentCredentialSpec",
    "ApiMetadataObject",
    "ApiMetadataOutput",
    "AuthInput",
    "AuthOutput",
    "AuthStatus",
    "BaseConnectionConfig",
    "BaseMetadataConfig",
    "CheckTier",
    "CloudEventEnvelope",
    "EventFilterRule",
    "EventTriggerConfig",
    "FileUploadResponse",
    "HandlerCredential",
    "ManifestInput",
    "MetadataInput",
    "MetadataOutput",
    "PreflightCheck",
    "PreflightGateMode",
    "PreflightInput",
    "PreflightOutput",
    "PreflightStatus",
    "SqlMetadataObject",
    "SqlMetadataOutput",
    "SubscriptionConfig",
    "WarmupInput",
    "WarmupObservation",
    "WarmupState",
    "flatten_credentials_to_pairs",
    "normalize_credentials",
    "unverifiable_preflight_result",
]


# Named for application_sdk.handler.service, not this module: the only lines
# logged here are normalize_credentials' "Converting v2 ..." lines, which moved
# from that module and keep its logger name so log queries are unchanged.
logger = get_logger("application_sdk.handler.service")


class _DictLikeConfigBase(BaseModel):
    """Shared implementation for the connection / metadata config bases.

    Provides the dict / Mapping protocol so existing callers that consumed
    the previous ``dict[str, Any]`` field do not need to change.  Supported::

        cfg["k"]                  cfg.get("k", default)   "k" in cfg
        cfg.keys()                cfg.values()            cfg.items()
        len(cfg)                  for k, v in cfg: ...

    ``__getitem__`` lookups try declared field names, then aliases, then
    ``model_extra``.  Iteration delegates to Pydantic's native
    :meth:`BaseModel.__iter__`, which yields all declared fields plus
    extras.

    Not intended to be subclassed directly — use
    :class:`BaseConnectionConfig` or :class:`BaseMetadataConfig`.
    """

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    def __getitem__(self, key: str) -> Any:
        if key in type(self).model_fields:
            return getattr(self, key)
        for name, field_info in type(self).model_fields.items():
            if field_info.alias == key:
                return getattr(self, name)
        if self.model_extra and key in self.model_extra:
            return self.model_extra[key]
        # conformance: ignore[E007] __getitem__ must raise KeyError per Mapping protocol; callers use get() for safe access
        # conformance: ignore[E012] KeyError is required by the Mapping/__getitem__ protocol; tests/unit/handler/test_contracts.py:295 asserts KeyError
        raise KeyError(key)

    def get(self, key: str, default: Any = None) -> Any:
        """Dict-style accessor with default — mirrors ``dict.get``."""
        try:
            return self[key]
        except KeyError:
            # conformance: ignore[E007] KeyError is expected control-flow; logging every dict.get() miss would be noisy
            return default

    def __contains__(self, key: object) -> bool:
        if not isinstance(key, str):
            return False
        try:
            self[key]
        # conformance: ignore[E012] KeyError is required by the Mapping/__contains__ protocol; AppError would break stdlib interop
        except KeyError:
            # conformance: ignore[E007] __contains__ returning False on KeyError is expected protocol behaviour; not an error condition
            return False
        return True

    def keys(self) -> list[str]:
        """Mirrors ``dict.keys`` over declared fields plus extras."""
        return [k for k, _ in self]

    def values(self) -> list[Any]:
        """Mirrors ``dict.values`` over declared fields plus extras."""
        return [v for _, v in self]

    def items(self) -> list[tuple[str, Any]]:
        """Mirrors ``dict.items`` over declared fields plus extras."""
        return [(k, v) for k, v in self]

    def __len__(self) -> int:
        return sum(1 for _ in self)


class BaseConnectionConfig(_DictLikeConfigBase):
    """Base type for preflight and metadata connection configuration.

    Replaces ``dict[str, Any]`` as the type of ``PreflightInput.connection_config``
    and ``MetadataInput.connection_config``.  ``extra="allow"`` keeps raw-dict
    inputs from breaking on ingress; apps should subclass and declare fields
    with **real types** instead of carrying forward stringified JSON::

        class MyAppConnectionConfig(BaseConnectionConfig):
            include_filter: dict[str, list[str]] = Field(
                default_factory=dict, alias="include-filter"
            )
            exclude_filter: dict[str, list[str]] = Field(
                default_factory=dict, alias="exclude-filter"
            )

    The subclass can then be used directly in the handler::

        async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
            config = MyAppConnectionConfig.model_validate(
                input.connection_config.model_dump()
            )

    If the UI is generated from the contract toolkit (app.pkl), the subclass
    fields should mirror the ``uiConfig.tasks[*].inputs`` entries so the
    generated preflight metadata contract stays aligned with the UI contract.

    .. note::

        **Consumption is dict-compatible.**  In addition to attribute access
        (``cfg.host``), the full Mapping protocol from the old
        ``dict[str, Any]`` type continues to work — no caller-side
        migration needed::

            cfg["host"]               # KeyError if absent
            cfg.get("host", default)  # safe accessor with default
            "host" in cfg             # membership test
            cfg.keys() / .values() / .items()
            len(cfg)
            for k, v in cfg: ...

        Lookups try declared field names first, then aliases, then extras.
    """


class BaseMetadataConfig(_DictLikeConfigBase):
    """Base type for form-level metadata forwarded alongside preflight credentials.

    Captures the UI form state sent by the frontend (extraction type, filter
    keys, user-entered prefixes, etc.).  Apps subclass this to declare fields
    with **real types**::

        class MyAppMetadataConfig(BaseMetadataConfig):
            include_filter: dict[str, list[str]] = Field(
                default_factory=dict, alias="include-filter"
            )
            exclude_filter: dict[str, list[str]] = Field(
                default_factory=dict, alias="exclude-filter"
            )

    If the UI is generated from the contract toolkit (app.pkl), the subclass
    fields should mirror the ``uiConfig.tasks[*].inputs`` entries so the
    generated metadata contract stays aligned with the UI contract.

    Dict-style consumption (``cfg["k"]``, ``cfg.get(...)``, ``"k" in cfg``) is
    backward-compatible — see :class:`BaseConnectionConfig` for details.
    """


class HandlerCredential(BaseModel):
    """A single credential key-value pair for HTTP handler inputs.

    Credentials are always transmitted as opaque key/value strings.
    Interpretation (e.g., as OAuth token, API key, password) is the
    handler's responsibility.
    """

    model_config = ConfigDict(frozen=True)

    key: str
    """Credential key (e.g., 'api_key', 'username')."""

    value: str
    """Credential value (sensitive — never log this directly)."""

    @classmethod
    def list_from_raw(cls, creds_dict: dict[str, Any]) -> list[HandlerCredential]:
        """Build a credential list from a raw resolved credential dict.

        Produces the same v3 ``[{key, value}]`` shape Heracles sends on the
        HTTP path, so a handler's ``input.credentials`` round-trips identically
        whether creds arrive over HTTP or are resolved inside the injected
        preflight gate. Nested ``extra`` keys flatten to ``extra.<k>``.
        """
        return [
            cls(key=pair["key"], value=pair["value"])
            for pair in flatten_credentials_to_pairs(creds_dict)
        ]


def _serialize_credential_value(value: object) -> str:
    if isinstance(value, str):
        return value
    return ascii_json_text(value)


def flatten_credentials_to_pairs(creds_dict: dict[str, Any]) -> list[dict[str, str]]:
    """Flatten a credential dict to v3 ``[{key, value}]`` pairs.

    Nested ``extra`` is hoisted to ``extra.<k>`` keys. Shared by the HTTP
    preflight path (heracles-normalized requests) and the injected gate's
    resolved-credential conversion so both emit identical shapes.

    These pairs are the only credential view a gate-side handler ever sees, so
    ``extra`` is decoded through :func:`parse_credentials_extra` — the same
    decoder the runtime clients use — rather than shape-matched here. Anything
    the runtime client can resolve out of ``extra`` must therefore also be
    reachable in this view; a second, narrower reader is how the two views
    drift apart and the gate starts blocking on params the extraction path
    would have found.

    ``strict=False``: flattening runs on the HTTP request path and inside the
    injected gate, neither of which has a caller positioned to act on a parse
    failure. An unusable ``extra`` is dropped here and the runtime client
    raises the typed error on its own path.
    """
    pairs: list[dict[str, str]] = []
    extra = parse_credentials_extra(creds_dict, strict=False)
    for key, value in creds_dict.items():
        if key == "extra" or value is None:
            continue
        pairs.append({"key": key, "value": _serialize_credential_value(value)})
    for key, value in extra.items():
        if value is not None:
            pairs.append(
                {"key": f"extra.{key}", "value": _serialize_credential_value(value)}
            )
    return pairs


_CREDENTIAL_KEYS = frozenset(
    {
        "host",
        "port",
        "authType",
        "username",
        "password",
        "connectorType",
        "connectorConfigName",
        "extra",
    }
)


# v2-compat: remove when Heracles sends credentials in v3 list[{key, value}] format.
def normalize_credentials(
    body: dict[str, Any],
    *,
    keys: Collection[str] | None = None,
    extra_keys: Collection[str] = (),
) -> dict[str, Any]:
    """Normalize v2 credential formats to v3 list[{key, value}] format.

    Moved from ``application_sdk.handler.service._normalize_credentials`` so the
    consolidated API host can use it; the behaviour is unchanged. Handles three
    formats:

    1. v3 array (already correct) -- the body is returned as is:
        {"credentials": [{"key": "host", "value": "..."}]}

    2. v2 nested dict (Heracles internal):
        {"credentials": {"host": "...", "username": "...", "extra": {...}}}

    3. v2 flat top-level (Heracles credential test):
        {"host": "...", "authType": "basic", "password": "...", "extra": {...}}

    In formats 2 and 3 only ``credentials`` is replaced; every other key of the
    body (including format 3's flat keys) is kept as sent. A route that turns
    the body into a workflow configuration takes the credentials out with
    :func:`_pop_inline_credentials`, which removes those flat keys too.

    ``keys`` is the set of v2 flat top-level keys treated as credential
    material; ``None`` means :data:`_CREDENTIAL_KEYS`. A body carrying any of
    them is a format-3 credential. ``extra_keys`` are lifted with them once a
    body is one, but never make it one: the handler routes pass the top-level
    fields of the app's generated credential form (``kerberos``, ``jdbcUrl``),
    which include names as generic as ``name`` that a workflow body can carry.

    Returns the body with credentials normalized to v3 array format.
    """
    credential_keys = _CREDENTIAL_KEYS if keys is None else frozenset(keys)
    lifted_keys = credential_keys | frozenset(extra_keys)
    creds = body.get("credentials")

    # Already v3 array format — no conversion needed
    if isinstance(creds, list):
        return body

    # Format 2: nested dict under "credentials" key
    if isinstance(creds, dict):
        logger.info(
            "Converting v2 nested-dict credentials to v3 list, keys=%s",
            list(creds.keys()),
        )
        return {**body, "credentials": flatten_credentials_to_pairs(dict(creds))}

    # Format 3: flat top-level keys (detect by presence of known credential keys)
    if creds is None and credential_keys & body.keys():
        flat_creds = {k: body[k] for k in list(body.keys()) if k in lifted_keys}
        logger.info(
            "Converting v2 flat top-level credentials to v3 list, keys=%s",
            list(flat_creds.keys()),
        )
        return {**body, "credentials": flatten_credentials_to_pairs(flat_creds)}

    return body


def _pop_inline_credentials(
    body: dict[str, Any], *, sent_flat: bool, keep: Collection[str] = ()
) -> object:
    """Take the inline credentials out of a normalized body; return them.

    *body* is the output of the route's credential normalizer (by default
    :func:`normalize_credentials`) and is changed in place. *sent_flat* is
    whether the body as sent had no ``credentials`` value, absent or null
    (the normalizer treats both alike), i.e. whether a list found there now
    was lifted from format-3 flat top-level keys.

    The normalizer leaves those flat keys in the body, so removing only
    ``credentials`` would hand ``password`` and ``username`` to the workflow
    input, and an input with ``extra="allow"`` keeps them all the way into
    workflow history. Every top-level key a pair was lifted from is removed
    as well. The pair keys are the normalizer's own choice, so a connector's
    credential-form keys go too. ``extra`` is removed even when it yielded no
    pair: an unparseable ``extra`` is dropped from the pairs but still holds
    whatever the caller sent.

    *keep* names top-level keys never removed: ``/start`` passes the fields
    its input type declares, so a field the contract asks for by name (a form
    key as generic as ``name``) still reaches the input it was sent for.
    """
    credentials = body.pop("credentials", None)
    if sent_flat and isinstance(credentials, list):
        lifted = {"extra"}
        for pair in credentials:
            key = pair.get("key") if isinstance(pair, dict) else None
            if isinstance(key, str):
                lifted.add(key.split(".", 1)[0])
        for key in lifted.difference(keep):
            body.pop(key, None)
    return credentials


class AuthStatus(SerializableEnum):
    """Result of an authentication attempt."""

    SUCCESS = "success"
    FAILED = "failed"
    EXPIRED = "expired"
    INVALID_CREDENTIALS = "invalid_credentials"

    @property
    def http_status(self) -> int:
        """HTTP status code that should accompany this auth result."""
        return _AUTH_STATUS_HTTP_CODES[self]

    @property
    def is_success(self) -> bool:
        """Whether this status represents a successful authentication."""
        return self.http_status < 400


# Placed outside the class because StrEnum treats class-level dicts as
# member values.  Kept right next to AuthStatus so that adding a new
# member without updating this map fails loudly at runtime.
_AUTH_STATUS_HTTP_CODES: dict[AuthStatus, int] = {
    AuthStatus.SUCCESS: 200,
    AuthStatus.FAILED: 401,
    AuthStatus.EXPIRED: 401,
    AuthStatus.INVALID_CREDENTIALS: 401,
}

#: Public name for the AuthStatus → HTTP status map (the serving routes read it).
AUTH_STATUS_HTTP_CODES = _AUTH_STATUS_HTTP_CODES


class _HandlerRequestInput(BaseModel):
    """The entry-point routing and agent-credential fields every handler
    request takes — shared by :class:`AuthInput`, :class:`PreflightInput`,
    :class:`WarmupInput` and :class:`MetadataInput` so an alias or doc change
    is made once."""

    entrypoint: str = ""
    """Bare entry-point name (e.g. ``asset-export-advanced``) — authoritative
    when present. The orchestrator resolves it from the Global Marketplace app
    catalog and sends it explicitly, so dispatch is an exact lookup with no
    parsing of ``entrypoint_ref``. Empty for single-entrypoint apps and for
    older orchestrators that send only ``entrypoint_ref`` (the transitional
    suffix-match fallback)."""

    entrypoint_ref: str = Field(
        default="",
        validation_alias=AliasChoices("entrypoint_ref", "connector"),
        serialization_alias="connector",
    )
    """App-qualified entry-point reference (``{app_name}-{entrypoint.name}``).

    Legacy connector wire value (bundle-prefixed), carried as the ``connector``
    key. **Informational only** — per-entrypoint routing uses the exact
    :attr:`entrypoint` field; this is no longer parsed for dispatch. Retained
    for back-compat and for handlers that still read it."""

    agent_json: _AgentCredentialSpec | None = Field(
        default=None,
        validation_alias=AliasChoices("agent_json", "agentJson", "agent-json"),
    )
    """Optional agent-shape credential *reference* (SDR / customer-infra only).

    SDR connectors receive their credential as an agent-json reference: the real
    secret lives in the customer's Dapr / K8s secret store and only the worker
    can dereference it (``secret-path``). When set, the SDR Temporal activity
    resolves this reference to concrete :attr:`credentials` *before* the handler
    runs (``AgentCredentialSpec`` → ``CredentialRef`` → ``CredentialResolver``),
    exactly as the injected preflight gate does. ``None`` on the HTTP / direct
    path, where :attr:`credentials` already carries resolved values.
    Backward-compatible: absent ⇒ behavior is unchanged."""


class AuthInput(_HandlerRequestInput):
    """Input for the test_auth handler operation."""

    credentials: list[HandlerCredential] = []
    """Credentials to authenticate with."""

    connection_id: str = ""
    """Optional connection ID for context."""

    timeout_seconds: int = 30
    """Maximum seconds to wait for auth response."""


class AuthOutput(BaseModel):
    """Output from the test_auth handler operation."""

    status: AuthStatus
    """Authentication result status."""

    message: str = ""
    """Human-readable status message."""

    identities: list[str] = []
    """Verified identities (e.g., usernames, roles)."""

    scopes: list[str] = []
    """Authorized scopes or permissions."""

    expires_at: str = ""
    """ISO-8601 expiry timestamp (empty if no expiry)."""

    error: FailureDetails | None = None
    """Typed failure for a failed result, e.g. ``AuthError(...).to_failure_details()``.

    A bare ``AppError`` is coerced. On a failed result its ``message`` replaces
    :attr:`message`, so every caller (HTTP and SDR) reads the same text."""

    @field_validator("error", mode="before")
    @classmethod
    def _coerce_error(cls, value: object) -> object:
        if isinstance(value, AppError):
            return value.to_failure_details()
        return value

    @model_validator(mode="after")
    def _error_message_wins(self) -> AuthOutput:
        if self.error is not None and not self.status.is_success:
            self.message = self.error.message
        return self


class PreflightStatus(SerializableEnum):
    """Overall preflight verdict — decides the gate.

    ``NOT_READY`` blocks the run only when the app has opted into hard mode
    (``preflight_gate_mode = "hard"``); the default posture is soft, where a
    ``NOT_READY`` verdict is reported (``outcome="would_block"``) but the run
    proceeds. ``READY`` proceeds. ``PARTIAL`` is deprecated: the gate treats
    it exactly like ``READY``, so it can conceal a blocking source failure
    behind a degraded label. Return ``READY`` when extraction can proceed
    (advisory failed checks stay visible as typed rows) or ``NOT_READY`` when
    it cannot. The gate emits a ``DeprecationWarning`` when a handler returns
    ``PARTIAL``. The member is removed in the first minor release after the
    reference apps stop returning it; v3.40.0 is the planning anchor, and B003
    flags the notice if that release arrives first. Also surfaced to the Sage
    UI, the connector-pulse dashboard, and the Automation Engine event.
    """

    __deprecated_members__: ClassVar[dict[str, str]] = {
        "PARTIAL": (
            "PreflightStatus.PARTIAL is deprecated; use PreflightStatus.READY when "
            "extraction can proceed or PreflightStatus.NOT_READY when it cannot "
            "instead — will be removed in v3.40.0, the first minor release after "
            "the reference apps stop returning it."
        ),
    }

    READY = "ready"
    NOT_READY = "not_ready"
    PARTIAL = "partial"
    PENDING = "pending"
    """Set by the SDK on ``/check``, never by a handler, and never by the gate:
    the checks that ran passed, but the ``WARMUP``-tier checks have not, because
    the source's compute is not ``READY`` yet (or was not probed).
    :attr:`PreflightOutput.warmup` says which. ``NOT_READY`` always wins over it.
    The gate treats a handler-returned ``PENDING`` like ``READY``."""


class PreflightGateMode(SerializableEnum):
    """The gate's posture for one app: what it does with a source it cannot certify.

    ``SOFT`` (default) reports and proceeds; ``HARD`` blocks the run. Declared on
    the App class as :attr:`~application_sdk.app.base.App.preflight_gate_mode`,
    where a bare ``"hard"`` string is still accepted and coerced once by
    :func:`~application_sdk.execution._temporal.preflight_gate.coerce_gate_mode`.
    The values are the ``gate_mode`` wire strings on every preflight row.
    """

    SOFT = "soft"
    HARD = "hard"

    @property
    def enforces(self) -> bool:
        return self is PreflightGateMode.HARD


class CheckTier(SerializableEnum):
    """Which tier a preflight check belongs to — what it needs in order to answer.

    ``PREFLIGHT`` checks need only the source's control plane (reachability,
    authentication, grant listing) and run straight away. ``WARMUP`` checks need
    source compute (a warehouse, a cluster, a pool) and run only once
    :meth:`Handler.warmup <application_sdk.handler.base.Handler.warmup>`
    reports :attr:`WarmupState.READY`. A check belongs to exactly one tier: the
    same query never runs in two.
    """

    PREFLIGHT = "preflight"
    WARMUP = "warmup"


ALL_CHECK_TIERS: frozenset[CheckTier] = frozenset(CheckTier)
"""Every tier — :attr:`PreflightInput.tiers`' default, for callers that do not
know about tiers."""


class WarmupState(SerializableEnum):
    """Where a source's compute is, as one warmup probe observed it.

    ``READY`` lets the ``WARMUP``-tier checks run. ``COLD``, ``WARMING`` and
    ``QUEUED`` mean "ask again": the gate polls on durable timers until the
    app's ceiling. ``UNAVAILABLE`` means the source will not get there on its
    own; the gate stops waiting and attributes the failure to the source.
    """

    COLD = "cold"
    WARMING = "warming"
    QUEUED = "queued"
    READY = "ready"
    UNAVAILABLE = "unavailable"

    @property
    def is_pending(self) -> bool:
        """Whether a later probe may still report ``READY``."""
        return self in (WarmupState.COLD, WarmupState.WARMING, WarmupState.QUEUED)


class WarmupObservation(BaseModel):
    """What one warmup probe saw — the return type of ``Handler.warmup``.

    Frozen: an observation is a fact about one moment. The gate and the
    ``/warmup`` route branch only on :attr:`state`; the other fields are for
    the customer-facing line and the poll cadence.
    """

    model_config = ConfigDict(frozen=True)

    state: WarmupState = WarmupState.READY
    """Where the source's compute is. Defaults to ``READY``, what
    ``Handler.warmup`` itself answers for an app with no warmup: an observation
    that names no state reports nothing to wait for, so the gate goes on as it
    would without a warmup rather than rejecting the payload."""

    source_state: str = ""
    """The source's own label for its state (e.g. Snowflake ``RESUMING``).
    Displayed, never branched on."""

    queued_queries: int | None = Field(default=None, ge=0)
    """How many statements are waiting on the source's compute for a slot (e.g.
    Snowflake ``SHOW WAREHOUSES.queued``). A count, not a duration. ``None``
    when the source does not report it."""

    next_poll_seconds: int | None = Field(default=None, ge=0)
    """The source's own suggestion for when to ask again. The gate honours it
    with a 5s floor and never polls past the ceiling. ``None``: no hint, so the
    gate backs off 5s doubling to 30s."""


class PreflightCheck(BaseModel):
    """Result of a single preflight check."""

    name: str = Field(..., min_length=1)
    """Check name (e.g., 'connectivity', 'permissions')."""

    passed: bool = False
    """Whether the check passed."""

    tier: CheckTier = CheckTier.PREFLIGHT
    """Tier this check belongs to. ``PREFLIGHT`` (the default) is left off the
    wire, so an app that never tiers its checks emits exactly the payload it
    did before tiers existed. A check that needs source compute to answer is
    ``WARMUP``."""

    message: str = ""
    """Deprecated: prefer :attr:`error`. Human-facing line shown when ``error``
    is unset. If ``error`` is set, its ``message``/``suggested_action`` win and
    this is ignored. Kept for handlers not yet migrated to typed errors."""

    error: FailureDetails | None = None
    """Typed failure for a failed check — set only on failed checks.

    Pass a wire ``FailureDetails``, e.g.
    ``AuthError(message=..., suggested_action=..., cause=exc).to_failure_details()``
    — the statically-typed form. A bare ``AppError`` instance is also accepted at
    runtime (a field validator coerces it), but type-checkers require the explicit
    ``.to_failure_details()`` call. Carries category / code / audience / retryable
    / suggested_action and a redacted, capped ``cause_repr``. Takes precedence over
    :attr:`message`. Ignored on a passed check."""

    duration_ms: float = -1.0
    """How long the check took in milliseconds. ``-1.0`` means not measured —
    the default is a sentinel, not an elapsed time, so an unset value is never
    mistaken for an instant check. Kept non-optional (not ``None``) so the key
    survives ``exclude_none`` dumps and stays numeric for ClickHouse readers."""

    @field_validator("error", mode="before")
    @classmethod
    def _coerce_error(cls, value: object) -> object:
        if isinstance(value, AppError):
            return value.to_failure_details()
        return value

    @property
    def resolved_message(self) -> str:
        """Message under the precedence rule: a failed check's ``error`` wins."""
        if self.error is not None and not self.passed:
            return self.error.message
        return self.message

    @property
    def resolved_suggested_action(self) -> str:
        """Suggested action from a failed check's ``error``; empty otherwise."""
        if self.error is not None and not self.passed:
            return self.error.suggested_action or ""
        return ""

    def to_wire(self) -> dict[str, Any]:
        """This check as the dict every consumer outside the SDK receives.

        ``message`` is overwritten with :attr:`resolved_message`, so a failed
        check's typed ``error`` wins over its deprecated ``message`` field and a
        reader never has to apply that precedence itself.

        Returns:
            The check, JSON-mode dumped with unset fields dropped.
        """
        dumped = self.model_dump(mode="json", exclude_none=True)
        dumped["message"] = self.resolved_message
        if self.tier is CheckTier.PREFLIGHT:
            del dumped["tier"]
        return dumped


class _SourceRequestInput(_HandlerRequestInput):
    """The fields every source-probing handler operation takes — ``/check``'s
    body, shared by :class:`PreflightInput` and :class:`WarmupInput` so the UI
    sends one payload to both routes."""

    credentials: list[HandlerCredential] = []
    """Credentials to use during preflight."""

    credentials_by_name: dict[str, list[HandlerCredential]] = Field(
        default_factory=dict
    )
    """Resolved credentials grouped by ref name for multi-credential apps.

    Keyed by the app's declared ``ExtractionInput.preflight_credential_refs`` name;
    each group has the same flat ``[{key, value}]`` shape as :attr:`credentials`.
    Populated only on the gate path for multi-credential apps; empty on the
    single-credential and HTTP/SDR paths, which use :attr:`credentials`."""

    connection_config: BaseConnectionConfig = Field(
        default_factory=BaseConnectionConfig
    )
    """Connection configuration (host, port, database, etc.).

    Pass a :class:`BaseConnectionConfig` subclass for strong typing.  Raw dicts
    are accepted for backward compatibility via ``extra="allow"``.
    """

    metadata: BaseMetadataConfig = Field(default_factory=BaseMetadataConfig)
    """Form-level metadata forwarded by heracles alongside the credential.

    Contains the full UI form state (extraction type, source, user-entered
    prefixes, filter keys, etc.) as sent by the frontend.  Handlers that need
    form fields unavailable in the credential body can read them here.
    All other handlers can ignore this field safely.

    Pass a :class:`BaseMetadataConfig` subclass for strong typing.  Raw dicts
    are accepted for backward compatibility via ``extra="allow"``.
    """


class PreflightInput(_SourceRequestInput):
    """Input for the preflight_check handler operation."""

    checks_to_run: list[str] = []
    """Specific checks to run (empty = run all)."""

    tiers: frozenset[CheckTier] = ALL_CHECK_TIERS
    """Run only the checks in these tiers. The default, every tier, is for
    callers that do not know about tiers (``/check`` without ``tiers``, SDR),
    the same shape as :attr:`checks_to_run`'s "empty = run all".

    A handler should skip checks outside the requested tiers: an expensive
    ``WARMUP`` probe against cold compute is what ``tiers={PREFLIGHT}`` exists
    to avoid. The SDK checks every returned row's tier against this set after
    the call, and a row outside it gets no verdict rather than a silent drop."""

    @field_validator("tiers")
    @classmethod
    def _tiers_not_empty(cls, value: frozenset[CheckTier]) -> frozenset[CheckTier]:
        # An empty set would run no check and still read as a verdict.
        if not value:
            raise ValueError(
                "tiers must name at least one tier; omit it for every tier"
            )
        return value

    timeout_seconds: int = 60
    """Maximum seconds the handler has to run all checks.

    On the injected gate path this is what remains of the app's gate budget
    after credential resolution, and the gate cancels the handler when it
    elapses. A handler that bounds every probe to this value returns its own
    typed verdict before the cancel; one that does not is ended by the gate with
    no check evidence. Advisory on the HTTP ``/check`` and SDR paths, which are
    not bounded by the gate."""


class WarmupInput(_SourceRequestInput):
    """Input for the optional ``Handler.warmup`` probe: ``/check``'s body, plus
    how long one probe may wait."""

    probe_timeout_seconds: int = 10
    """How long this probe may wait for the source to answer — the app's
    ``App.preflight_warmup_probe_timeout_seconds``. A probe still pending at
    this point reports ``WARMING`` (or ``QUEUED``) and returns; the SDK cancels
    one that does not, and reads the overrun as ``WARMING``."""


class ManifestInput(BaseModel):
    """Input for the optional ``Handler.compute_manifest`` operation."""

    entrypoint: str
    """The entry point whose manifest is requested."""

    manifest: dict[str, Any]
    """Its generated manifest, tokens already resolved. Open on purpose: the
    DAG is a passthrough contract with Automation Engine."""

    fe_inputs: dict[str, Any] = Field(default_factory=dict)
    """The decoded setup-form values; empty when the request sends none."""


class PreflightOutput(BaseModel):
    """Output from the preflight_check handler operation."""

    status: PreflightStatus
    """Overall verdict — decides the gate. ``NOT_READY`` blocks the run only in
    hard mode (per-app opt-in); the default soft posture reports it and
    proceeds. ``READY`` proceeds. ``PARTIAL`` is deprecated (removal anchored
    at v3.40.0) and proceeds like ``READY`` until then. The handler computes
    this itself."""

    checks: list[PreflightCheck] = []
    """Individual check results (display + failure attribution)."""

    message: str = ""
    """Human-readable summary. Seeds the gate's abort reason when set."""

    error: FailureDetails | None = None
    """Typed aggregate failure — the reason the overall verdict is NOT_READY,
    mirroring :attr:`PreflightCheck.error`. Lets the aggregate reason carry
    category / audience / suggested_action / evidence instead of degrading to the
    bare :attr:`message` string. Additive and optional: handlers that set only
    ``message`` are unaffected, and the gate prefers this when present. A bare
    ``AppError`` assigned here is coerced via :meth:`AppError.to_failure_details`.

    Populated by the SDR preflight when it downgrades a READY verdict to
    NOT_READY on a blocking infra-access row (secret store, object store,
    deployment reachability) — pinned to the first such failure so the banner
    is not a non-fatal row. Left ``None`` when the verdict is PARTIAL or when
    only non-fatal rows failed; the gate then falls back to a failed check's
    own error, then to ``message``."""

    total_duration_ms: float = 0.0
    """Total time for all checks in milliseconds.

    Deliberately NOT the ``-1.0`` sentinel its per-check sibling uses: this
    field is an accumulator (the SDR surface does ``+= elapsed_ms`` on it), so
    its default must be the additive identity. ``0.0`` here means "nothing
    added yet", which is a different statement from a per-check duration that
    was never measured."""

    warmup: WarmupObservation | None = None
    """The warmup observation behind a ``PENDING`` status, set by the SDK.

    On ``/check``: the probe's observation when the request asked for the
    ``WARMUP`` tier and the source was not ``READY``; ``None`` when warmup was
    not probed. Never set on the gate path, which probes the warmup in an
    activity of its own. A handler leaves it unset."""

    @field_validator("error", mode="before")
    @classmethod
    def _coerce_error(cls, value: object) -> object:
        if isinstance(value, AppError):
            return value.to_failure_details()
        return value

    @property
    def resolved_message(self) -> str:
        """Aggregate message under the precedence rule: ``error`` wins when set."""
        if self.error is not None:
            return self.error.message
        return self.message


UNVERIFIABLE_CHECK_NAME = "preflightVerdict"
"""Name of the one check an unverifiable source's verdict carries."""


def unverifiable_preflight_result(
    exc: BaseException, app_name: str, *, include_cause: bool = True
) -> PreflightOutput:
    """The ``NOT_READY`` verdict for a source that raised instead of answering.

    Shaped as a normal handler verdict with one failed check so every surface
    that renders a verdict renders this one the same way. A typed
    :class:`~application_sdk.errors.base.AppError` keeps its own leaf. Anything
    else is an app fault the taxonomy has no leaf for yet: ``INTERNAL`` with
    ``classification_pending``, never a timeout, so an ``AttributeError`` does
    not reach the Automation Engine as a slow source.

    ``include_cause=False`` drops ``cause_repr``, which is the raw exception text
    after secret redaction and still names hosts, ports and accounts. An HTTP
    caller must not receive it; Temporal history and the store may.

    Never raises: a typed leaf whose own details cannot be built degrades to
    the untyped branch rather than escaping, because every caller sits on a
    path where an escape fails the gate open or the HTTP route with a 500.
    """
    details = _leaf_details(exc)
    if details is None:
        details = InternalError(
            message=f"Preflight could not be verified: {sanitize_cause_repr(exc)}",
            app_name=app_name,
            cause=exc,
            retryable=False,
            component="preflight_handler",
            classification_pending=True,
        ).to_failure_details()
    updates: dict[str, Any] = {}
    if details.app_name is None:
        updates["app_name"] = app_name
    if not include_cause:
        updates["cause_repr"] = None
    if updates:
        details = details.model_copy(update=updates)
    return PreflightOutput(
        status=PreflightStatus.NOT_READY,
        message=details.message,
        checks=[
            PreflightCheck(name=UNVERIFIABLE_CHECK_NAME, passed=False, error=details)
        ],
    )


def _leaf_details(exc: BaseException) -> FailureDetails | None:
    if not isinstance(exc, AppError):
        return None
    try:
        return exc.to_failure_details()
    except Exception as conversion_error:  # noqa: BLE001 — falls back to an InternalError from the sanitized cause; logged by type only
        # The caller falls back to an InternalError built from the sanitized
        # cause, so the run still reports; this line says why the leaf's own
        # typed details were lost. Type names only: the conversion error is
        # typically FailureDetails' own ValidationError, whose text quotes the
        # rejected input — including a secret-named evidence value the
        # denylist refused — so neither its message nor exc_info is logged.
        # conformance: ignore[E005,L004] exc_info would render the rejected (possibly secret) input verbatim
        logger.warning(
            "%s could not build its FailureDetails (%s); reporting it as an "
            "unverifiable internal error",
            type(exc).__name__,
            type(conversion_error).__name__,
        )
        return None


# ---------------------------------------------------------------------------
# Metadata object models — one per frontend widget type
# ---------------------------------------------------------------------------


class SqlMetadataObject(BaseModel):
    """A row for the **sqltree** frontend widget.

    The sqltree widget expects a flat list of catalog/schema pairs.
    The frontend groups them into a tree (catalogs → schemas).
    """

    TABLE_CATALOG: str
    """Database / catalog name."""

    TABLE_SCHEMA: str
    """Schema name."""


class ApiMetadataObject(BaseModel):
    """A node for the **apitree** frontend widget.

    Supports arbitrarily nested hierarchies — each node can contain
    child nodes via the ``children`` field.
    """

    value: str
    """Unique identifier for this node (used as the selection value)."""

    title: str
    """Display label shown in the tree UI."""

    node_type: str = ""
    """Optional type discriminator (e.g., 'tag', 'project', 'folder')."""

    children: list[ApiMetadataObject] = []
    """Child nodes (empty for leaf nodes)."""


# Resolve the recursive forward reference for ApiMetadataObject.children
ApiMetadataObject.model_rebuild()


# ---------------------------------------------------------------------------
# Metadata input / output contracts
# ---------------------------------------------------------------------------


class MetadataInput(_HandlerRequestInput):
    """Input for the fetch_metadata handler operation."""

    credentials: list[HandlerCredential] = []
    """Credentials to use for metadata discovery."""

    metadata_template_key: str = Field(
        default="",
        validation_alias=AliasChoices(
            "metadata_template_key", "metadataTemplateKey", "type"
        ),
    )
    """Metadata source routing key for multi-source metadata widgets (e.g.
    ``tags`` / ``connectors`` / ``typenames``).

    Wire compatibility: the orchestrator sends this as ``metadataTemplateKey``
    (with a ``type`` mirror added by its app client); both are accepted here via
    the validation alias, so the routing key lands in its documented home rather
    than being punned into :attr:`object_filter`. The metadata route still
    mirrors it onto ``object_filter`` when that is empty, for handlers that read
    the legacy field."""

    connection_config: BaseConnectionConfig = Field(
        default_factory=BaseConnectionConfig
    )
    """Connection configuration.

    Pass a :class:`BaseConnectionConfig` subclass for strong typing.  Raw dicts
    are accepted for backward compatibility via ``extra="allow"``.
    """

    object_filter: str = ""
    """Filter pattern (e.g., 'public.*', 'mydb.myschema.*')."""

    include_fields: bool = True
    """Whether to include field/column details."""

    max_objects: int = 1000
    """Maximum number of objects to return."""

    timeout_seconds: int = 120
    """Maximum seconds to wait for metadata fetch."""


class MetadataOutput(BaseModel):
    """Base output from the fetch_metadata handler operation.

    Do not instantiate directly — use ``SqlMetadataOutput`` or
    ``ApiMetadataOutput`` instead.  This base class exists so the
    handler return type (``MetadataOutput``) covers both subtypes
    via ``isinstance``.
    """

    objects: list[Any] = []
    """Metadata objects. Subclasses narrow this type."""


class SqlMetadataOutput(MetadataOutput):
    """Metadata output for SQL connectors (sqltree widget).

    Each object is a flat ``{TABLE_CATALOG, TABLE_SCHEMA}`` row.
    The frontend groups rows into a catalog → schema tree.

    Example::

        SqlMetadataOutput(objects=[
            SqlMetadataObject(TABLE_CATALOG="DEFAULT", TABLE_SCHEMA="FINANCE"),
            SqlMetadataObject(TABLE_CATALOG="DEFAULT", TABLE_SCHEMA="SALES"),
        ])
    """

    objects: list[SqlMetadataObject] = []
    """Discovered catalog/schema pairs."""


class ApiMetadataOutput(MetadataOutput):
    """Metadata output for BI / API connectors (apitree widget).

    Each object is a ``{value, title, node_type, children}`` tree node.
    The backend builds the full hierarchy; the frontend renders it as-is.

    Example::

        ApiMetadataOutput(objects=[
            ApiMetadataObject(
                value="tag-1", title="Finance", node_type="tag",
                children=[
                    ApiMetadataObject(value="tag-1a", title="Revenue", node_type="tag"),
                ],
            ),
        ])
    """

    objects: list[ApiMetadataObject] = []
    """Top-level tree nodes."""


class EventFilterRule(BaseModel):
    """A single filter rule for matching incoming Dapr cloud events."""

    model_config = ConfigDict(frozen=True)

    path: str
    """CEL path to evaluate (e.g., 'event.data.type')."""

    operator: str
    """Comparison operator (e.g., '==')."""

    value: str
    """Expected value (e.g., 'metadata_extraction')."""


class EventTriggerConfig(BaseModel):
    """Configuration for an event-triggered workflow."""

    model_config = ConfigDict(frozen=True)

    event_id: str
    """Unique identifier used as the route segment (e.g., 'my-trigger')."""

    event_type: str
    """Dapr topic / event type (e.g., 'metadata_extraction')."""

    event_name: str
    """Logical event name used in subscription filter rules."""

    event_filters: list[EventFilterRule] = []
    """Additional CEL filter rules applied to the event."""


class SubscriptionConfig(BaseModel):
    """Configuration for a Dapr pub/sub subscription with a custom handler."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    component_name: str
    """Dapr pubsub component name."""

    topic: str
    """Topic to subscribe to."""

    route: str
    """Route path segment served at /subscriptions/v1/{route}."""

    handler: Callable[..., Awaitable[Any]]
    """Async callback invoked when a message arrives on this topic."""

    bulk_enabled: bool = False
    """Enable bulk subscribe for higher throughput."""

    bulk_max_messages: int = 100
    """Maximum messages per bulk batch."""

    bulk_max_await_ms: int = 40
    """Maximum milliseconds to wait for a full bulk batch."""

    dead_letter_topic: str | None = None
    """Optional dead-letter topic for failed messages."""


class CloudEventEnvelope(BaseModel):
    """Minimal representation of a Dapr CloudEvent envelope."""

    id: str
    source: str
    specversion: str
    type: str
    time: str
    topic: str
    data: dict[str, Any]
    datacontenttype: str = "application/json"


class FileUploadResponse(BaseModel):
    """Response from a file upload operation."""

    model_config = ConfigDict(populate_by_name=True, alias_generator=to_camel)

    id: str = ""
    version: str = "1"
    is_active: bool = True
    created_at: int = 0
    updated_at: int = 0
    file_name: str = ""
    raw_name: str = ""
    key: str = ""
    extension: str = ""
    content_type: str = ""
    file_size: int = 0
    is_uploaded: bool = False
    uploaded_at: str = ""


if TYPE_CHECKING:
    # Served at runtime by the deprecation __getattr__ below; bound here so
    # type checkers see the real type and __all__ names a defined symbol.
    from application_sdk.credentials.spec import AgentCredentialSpec

#: name -> (replacement, why). Importable from here only as a side effect
#: of an import; served once more, with a warning naming their home.
_DEPRECATED_CONSTANTS: dict[str, tuple[str, str]] = {
    "AgentCredentialSpec": (
        "application_sdk.credentials.spec.AgentCredentialSpec",
        "it was only ever re-exported here as a side effect of an import",
    ),
}

__getattr__ = _deprecation.deprecated_module_getattr(
    __name__, _DEPRECATED_CONSTANTS, remove_in="4.0.0"
)
