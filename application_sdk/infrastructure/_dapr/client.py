"""Dapr client implementations."""

import re
import warnings
from typing import Any

import httpx
import msgspec
from typing_extensions import deprecated

from application_sdk import _deprecation
from application_sdk.errors.leaves import NonJsonValueError
from application_sdk.infrastructure._dapr._dapr_errors import (
    DaprBinaryPayloadError,
    DaprListKeysUnsupportedError,
)
from application_sdk.infrastructure._dapr.http import AsyncDaprClient
from application_sdk.infrastructure.bindings import (
    BindingError,  # noqa: F401 — deprecated names kept importable from this module (shipped surface); removed with the class in v4.0
    BindingResponse,
    BindingUnavailableError,
)
from application_sdk.infrastructure.pubsub import (
    PubSubError,  # noqa: F401 — deprecated name kept importable from this module (shipped surface); removed with the class in v4.0
    PubSubUnavailableError,
    _MessageHandler,
)
from application_sdk.infrastructure.secrets import (
    SecretNotFoundError,
    SecretStoreAccessDeniedError,
    SecretStoreError,
    SecretStoreTransientError,
    SecretStoreUnavailableError,
)
from application_sdk.infrastructure.state import (
    StateStoreError,  # noqa: F401 — deprecated name kept importable from this module (shipped surface); removed with the class in v4.0
    StateStoreUnavailableError,
)
from application_sdk.observability.logger_adaptor import get_logger

logger = get_logger(__name__)

#: name -> (replacement, why). ``MessageHandler`` was importable from this
#: module through its own import; served by ``__getattr__`` below with a
#: warning on every access (FND-4892).
_DEPRECATED_CONSTANTS: dict[str, tuple[str, str]] = {
    "MessageHandler": (
        "SubscriptionConfig.handler in application_sdk.handler.contracts",
        "it typed PubSub.subscribe handlers, which DaprPubSub never called",
    ),
}


__getattr__ = _deprecation.deprecated_module_getattr(
    __name__,
    _DEPRECATED_CONSTANTS,
    remove_in="4.0.0",
    resolve=lambda _name: _MessageHandler,
)


@deprecated(
    "create_dapr_secret_store is deprecated; construct "
    "DaprSecretStore(client, store_name=...) directly. Will be removed in v4.0.0."
)
def create_dapr_secret_store(
    client: AsyncDaprClient,
    store_name: str = "secretstore",
) -> "DaprSecretStore":
    """Create a Dapr-backed secret store.

    Args:
        client: Dapr client instance.
        store_name: Name of the Dapr secret store component.

    Returns:
        Configured DaprSecretStore.
    """
    return DaprSecretStore(client, store_name=store_name)


class DaprStateStore:
    """Dapr-backed state store implementation."""

    def __init__(
        self,
        client: AsyncDaprClient,
        store_name: str = "statestore",
    ) -> None:
        """Initialize the Dapr state store.

        Args:
            client: Dapr client instance.
            store_name: Name of the Dapr state store component.
        """
        self._client = client
        self._store_name = store_name

    async def save(self, key: str, value: dict[str, Any]) -> None:
        """Save state via Dapr.

        Raises:
            NonJsonValueError: *value* holds a non-JSON value (``datetime``,
                ``Decimal``, ``NaN``...); raised before any request is sent.
            StateStoreUnavailableError: The sidecar or the store failed.
        """
        # Outside the try: a caller's bad value is not a store outage (FND-5458).
        NonJsonValueError.check(value, target=key, operation="save")
        try:
            await self._client.save_state(
                store_name=self._store_name,
                key=key,
                value=value,
            )
        # conformance: ignore[E004] re-raises as typed StateStoreUnavailableError with cause chain; traceback preserved
        except Exception as e:
            raise StateStoreUnavailableError(
                message=f"Failed to save state: {e}",
                key=key,
                operation="save",
                cause=e,
            ) from e

    async def load(self, key: str) -> dict[str, Any] | None:
        """Load state via Dapr."""
        try:
            data = await self._client.get_state(
                store_name=self._store_name,
                key=key,
            )
            if data:
                return msgspec.json.decode(data)
            return None
        # conformance: ignore[E004] re-raises as typed StateStoreUnavailableError with cause chain; traceback preserved
        except Exception as e:
            raise StateStoreUnavailableError(
                message=f"Failed to load state: {e}",
                key=key,
                operation="load",
                cause=e,
            ) from e

    async def delete(self, key: str) -> bool:
        """Delete state via Dapr."""
        try:
            await self._client.delete_state(
                store_name=self._store_name,
                key=key,
            )
            return True
        # conformance: ignore[E004] re-raises as typed StateStoreUnavailableError with cause chain; traceback preserved
        except Exception as e:
            raise StateStoreUnavailableError(
                message=f"Failed to delete state: {e}",
                key=key,
                operation="delete",
                cause=e,
            ) from e

    @deprecated(
        "DaprStateStore.list_keys is deprecated and will be removed in v4.0.0. A Dapr "
        "state store cannot list keys, so DaprStateStore.list_keys always raises "
        "DaprListKeysUnsupportedError. Track the keys you need explicitly in a "
        "saved state document instead: save() one key whose value lists them, "
        "and load() it back."
    )
    async def list_keys(self, prefix: str = "") -> list[str]:
        """List keys via Dapr.

        Note: Not all Dapr state stores support listing keys.
        This may raise NotImplementedError for some backends.
        """
        raise DaprListKeysUnsupportedError()


def is_dapr_transport_unavailable(exc: BaseException) -> bool:
    """True if *exc* is cold-start-shaped: a transport failure (connection
    refused, reset mid-handshake, read/write/close error, timeout) or a 5xx
    that survived the transport's own retries — as opposed to a 4xx or any
    other definitive, answered-and-rejected failure.

    Used by
    :meth:`~application_sdk.infrastructure._dapr.credential_vault.DaprCredentialVault._fetch_credential_config`
    (Dapr binding/object-store fetches). Some object-store bindings answer a
    missing key with a 5xx and a "not found" error body rather than an empty
    200; that caller recognises those bodies before consulting this predicate,
    so a 5xx reaching it is treated as a transport/availability problem. The
    Dapr *secrets* API doesn't have that luxury — see
    :func:`classify_secret_fetch_error`, which does NOT use this predicate,
    for why a bare 5xx isn't a safe "unreachable" signal there.
    """
    if isinstance(exc, httpx.TransportError):
        return True
    return isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code >= 500


#: Upper bound on how much of a non-JSON Dapr error body is copied into a
#: :class:`BindingUnavailableError` message. Dapr's own bodies are one short JSON object;
#: anything longer is an HTML error page from a proxy in front of the sidecar.
_DAPR_ERROR_BODY_MAX_CHARS = 512


def dapr_error_detail(exc: Exception) -> str | None:
    """Best-effort extraction of the Dapr HTTP API's error body from *exc*.

    Dapr answers a failed API call with a JSON body of the shape
    ``{"errorCode": "ERR_INVOKE_OUTPUT_BINDING", "message": "error invoking
    output binding eventstore: received status code 403"}`` — and logs that
    same text only at *debug* level in the sidecar (``pkg/api/http/http.go``
    in ``dapr/dapr``). The body is therefore the **only** place the real
    cause of a binding failure is available at default log levels; httpx's
    exception string carries just ``Server error '500 Internal Server Error'
    for url ...``. Returns ``None`` when *exc* is not an
    :class:`httpx.HTTPStatusError` or has an empty body; a non-JSON body is
    returned verbatim, truncated to :data:`_DAPR_ERROR_BODY_MAX_CHARS`.
    """
    if not isinstance(exc, httpx.HTTPStatusError):
        return None
    text = exc.response.text
    if not text:
        return None
    try:
        body = msgspec.json.decode(text)
    except (msgspec.DecodeError, UnicodeDecodeError):
        body = None  # a non-JSON body is returned verbatim below
    if isinstance(body, dict) and (body.get("errorCode") or body.get("message")):
        code = body.get("errorCode") or "unknown"
        message = body.get("message") or ""
        return f"dapr errorCode={code}: {message}".rstrip(": ")
    return text[:_DAPR_ERROR_BODY_MAX_CHARS]


#: Dapr secrets-API JSON error body ``errorCode`` values that unambiguously
#: mean "not ready yet" — as opposed to :data:`_ERR_SECRET_GET`, which Dapr
#: also returns for a *genuinely missing* key. Verified against a live Dapr
#: sidecar (v1.17, ``secretstores.local.file``): a key that is absent from an
#: already-initialized, correctly-configured store returns HTTP 500 with
#: ``errorCode=ERR_SECRET_GET`` — the exact same status+code a still-cold
#: component can return. Only "no secret store registered at all" gets its
#: own distinct code. See ``pkg/messages/errorcodes/errorcodes.go`` and
#: ``pkg/api/http/http_test.go`` in ``dapr/dapr`` for the canonical mapping.
_ERR_SECRET_STORES_NOT_CONFIGURED = "ERR_SECRET_STORES_NOT_CONFIGURED"

#: Dapr's "failed to get the secret" code. Dapr wraps *every* backend failure
#: in it — a genuinely-missing key, but also a throttled vault, an IAM/KMS
#: denial, or a secret scheduled for deletion — so the code alone never means
#: "absent". :func:`classify_secret_fetch_error` additionally requires the
#: message to match :data:`_SECRET_ABSENT_MESSAGE_RE`.
_ERR_SECRET_GET = "ERR_SECRET_GET"

#: Each secret-store backend's wording for "the requested secret does not
#: exist", matched against the backend part of the ``ERR_SECRET_GET`` message
#: (after :data:`_DAPR_SECRET_GET_PREFIX_RE` and the key itself are removed).
#: Allowlist, not denylist, and specific to the *secret* rather than any
#: "not found": a backend failure that names some other missing resource
#: (``KMS key not found``) is a store failure, as is any wording not listed, so
#: an unknown backend fails loudly instead of being silently read as "absent".
#: One alternative per backend (wordings from ``dapr/components-contrib``):
#:
#: * ``secretstores.local.file`` — ``secret <k> not found``
#: * Kubernetes — ``secrets "<k>" not found``
#: * GCP Secret Manager — ``rpc error: code = NotFound desc = Secret [<path>] not found``
#: * AWS Secrets Manager — ``ResourceNotFoundException: Secrets Manager can't
#:   find the specified secret.``
#: * Azure Key Vault — ``ERROR CODE: SecretNotFound``
#: * HashiCorp Vault — ``getSecret <k> failed secret key or version not exist``
#: * Kubernetes "invalid name" — ``invalid resource name "<k>": [may not
#:   contain '/']`` (client-go path-segment validation: ``may not contain
#:   '/'`` or ``may not contain '%'``).
#:   A name the store rejects as invalid cannot exist there, so the value is
#:   a literal, not a secret ref. Anchored on those reasons, never a bare
#:   "invalid" (``invalid credentials`` is an auth failure).
#:
#: ``secretstores.local.env`` never errors: it answers a missing variable with
#: an empty value, which callers already treat as absent.
_SECRET_ABSENT_MESSAGE_RE = re.compile(
    r"""\bsecrets?\s*(?:"[^"]*"|\[[^\]]*\])?\s*not\s+found"""
    r"|\bcode\s*=\s*NotFound\b"
    r"|\bResourceNotFoundException\b"
    r"|can'?t find the specified secret"
    r"|\bSecretNotFound\b"
    r"|secret key or version not exist"
    r"""|\binvalid resource name\s*(?:"[^"]*")?\s*:\s*\[may not contain '[/%]'""",
    re.IGNORECASE,
)

#: Each secret-store backend's wording for a *temporary* failure (throttling or
#: a transient server error). Matched like :data:`_SECRET_ABSENT_MESSAGE_RE`:
#: against the backend part of the ``ERR_SECRET_GET`` message, with Dapr's
#: wrapper and the key already removed. Narrow on purpose: anything not listed
#: stays a plain :class:`SecretStoreError`. Ported from #4598 (FND-4360).
#:
#: These follow each backend's documented error format and are not yet
#: confirmed against a production log:
#:
#: * AWS Secrets Manager — ``ThrottlingException``, ``TooManyRequestsException``,
#:   ``InternalServiceError``, ``Rate exceeded``
#: * GCP (gRPC) — ``code = ResourceExhausted``, ``code = Unavailable``,
#:   ``code = DeadlineExceeded``, ``code = Internal``
#: * Azure Key Vault (azure-sdk ``ResponseError``) — ``RESPONSE 429``,
#:   ``RESPONSE 5xx``
#: * Kubernetes / Vault — ``429`` with ``Too Many Requests``,
#:   ``the server is currently unable to handle the request``,
#:   ``etcdserver: request timed out``
_SECRET_TRANSIENT_MESSAGE_RE = re.compile(
    r"\b(?:ThrottlingException|TooManyRequestsException|InternalServiceError)\b"
    r"|\bRate exceeded\b"
    r"|\bcode\s*=\s*(?:ResourceExhausted|Unavailable|DeadlineExceeded|Internal)\b"
    r"|\bRESPONSE (?:429|5\d\d)\b"
    r"|\b429\b.*\bToo Many Requests\b"
    r"|\bthe server is currently unable to handle the request\b"
    r"|\betcdserver: request timed out\b",
    re.IGNORECASE | re.DOTALL,
)

#: Each secret-store backend's wording for a *permission denial* for the
#: calling identity. Matched like :data:`_SECRET_TRANSIENT_MESSAGE_RE`, and only
#: after the absent and transient checks, so a throttle never reads as a denial.
#: Narrow on purpose: anything not listed stays a plain
#: :class:`SecretStoreError`.
#:
#: * AWS Secrets Manager — ``AccessDeniedException``, ``is not authorized to
#:   perform``
#: * GCP (gRPC) — ``code = PermissionDenied``
#: * Azure Key Vault (azure-sdk ``ResponseError``) — ``RESPONSE 403``,
#:   ``Forbidden``
#: * Vault / Kubernetes — ``permission denied``, ``forbidden``
_SECRET_DENIED_MESSAGE_RE = re.compile(
    r"\bAccessDeniedException\b"
    r"|\bis not authorized to perform\b"
    r"|\bcode\s*=\s*PermissionDenied\b"
    r"|\bRESPONSE 403\b"
    r"|\bForbidden\b"
    r"|\bpermission denied\b"
    r"|\bis forbidden\b",
    re.IGNORECASE,
)

#: Dapr's own wrapper around the backend error (``pkg/messages`` in
#: ``dapr/dapr``): ``failed getting secret with key <k> from secret store <s>:``.
#: Stripped before matching so the wrapper's own words never count.
_DAPR_SECRET_GET_PREFIX_RE = re.compile(
    r"^failed getting secret with key\s.*?\sfrom secret store\s\S+:\s*", re.DOTALL
)


def _dapr_secrets_error_body(exc: httpx.HTTPStatusError) -> dict[str, Any] | None:
    """Best-effort parse of the Dapr secrets-API JSON error body
    (e.g. ``{"errorCode": "ERR_SECRET_GET", "message": "..."}``).

    Returns ``None`` if the response isn't that JSON shape — callers must
    treat that as "unknown", not as a positive signal either way.
    """
    try:
        body = exc.response.json()
    except Exception as e:
        logger.warning(
            "Could not parse Dapr secrets error body as JSON: %s", e, exc_info=True
        )
        return None
    return body if isinstance(body, dict) else None


def _backend_error(name: str, message: object) -> str:
    """The backend part of an ``ERR_SECRET_GET`` message.

    Dapr's wrapper is stripped and the key removed first, so neither the
    wrapper's words nor a key that itself says "not found" or reads like a
    throttle can sway the classification. The key is removed only as a whole
    token: removing every occurrence of a short name (``e``) would mangle the
    backend's own wording past recognition.
    """
    if not isinstance(message, str):
        return ""
    backend_error = _DAPR_SECRET_GET_PREFIX_RE.sub("", message, count=1)
    if not name:
        return backend_error
    return re.sub(rf"(?<![\w-]){re.escape(name)}(?![\w-])", "", backend_error)


def _keyless_status_error(exc: httpx.HTTPStatusError) -> httpx.HTTPStatusError:
    """*exc* with text that names only the status, for a classified error's cause.

    A cause's ``str()`` reaches the classified error's ``str()``, a wrapping
    error's ``cause_repr`` and the wire, and the redactor does not mask a URL
    path. httpx's text carries the request URL, whose path ends in the secret
    key. The request and response stay attached; callers still chain the
    original with ``raise ... from``.
    """
    return httpx.HTTPStatusError(
        f"HTTP {exc.response.status_code}", request=exc.request, response=exc.response
    )


def _secret_error_detail(name: str, exc: Exception) -> str:
    """What a failed secret fetch said, without the secret key.

    Becomes the classified error's message, which reaches ``str()``, logs and
    a wrapping error's ``cause_repr``, none of which redact a key in free text.
    So Dapr's ``failed getting secret with key <k> ...`` wrapper and the key
    are removed (:func:`_backend_error`), and an httpx error is reduced to its
    status code: its text carries the request URL, whose path ends in the key.
    Any other exception is named by type only, since its text is unknown.
    """
    if not isinstance(exc, httpx.HTTPStatusError):
        return type(exc).__name__
    status = exc.response.status_code
    try:
        body = msgspec.json.decode(exc.response.content)
    # conformance: ignore[E009] a non-JSON body is reported by status only; its text may carry the key
    except (msgspec.DecodeError, UnicodeDecodeError):
        body = None
    if not isinstance(body, dict):
        return f"HTTP {status}"
    code = body.get("errorCode") or "unknown"
    backend = _backend_error(name, body.get("message")).strip()
    return f"HTTP {status}, dapr errorCode={code}: {backend}".rstrip(": ")


def _is_secret_absent_message(name: str, message: object) -> bool:
    """Whether an ``ERR_SECRET_GET`` message says the key *name* doesn't exist."""
    return _SECRET_ABSENT_MESSAGE_RE.search(_backend_error(name, message)) is not None


def is_secret_absent_response(name: str, response: httpx.Response) -> bool:
    """Whether a Dapr secrets-API response says the key *name* doesn't exist.

    True only for a 5xx ``ERR_SECRET_GET`` whose message has a not-found shape,
    the same test :func:`classify_secret_fetch_error` uses for
    :class:`SecretNotFoundError`. *response*'s body must already be read.
    """
    if response.status_code < 500:
        return False
    try:
        body = msgspec.json.decode(response.content)
    # conformance: ignore[E009] a non-JSON body is not a not-found answer; the caller replays it
    except (msgspec.DecodeError, UnicodeDecodeError):
        return False
    return (
        isinstance(body, dict)
        and body.get("errorCode") == _ERR_SECRET_GET
        and _is_secret_absent_message(name, body.get("message"))
    )


def _is_secret_transient_message(name: str, message: object) -> bool:
    """Whether an ``ERR_SECRET_GET`` message is a temporary backend failure."""
    return (
        _SECRET_TRANSIENT_MESSAGE_RE.search(_backend_error(name, message)) is not None
    )


def _is_secret_denied_message(name: str, message: object) -> bool:
    """Whether an ``ERR_SECRET_GET`` message is a permission denial."""
    return _SECRET_DENIED_MESSAGE_RE.search(_backend_error(name, message)) is not None


def classify_secret_fetch_error(name: str, exc: Exception) -> SecretStoreError:
    """Classify a raw Dapr secret-fetch exception as unreachable / not-found /
    store failure / rejected.

    Raising a distinct type for the unreachable case lets callers retry a
    cold-start race without duck-typing exception text; raising
    :class:`SecretNotFoundError` for the genuinely-missing-key case (rather
    than a generic :class:`SecretStoreError`) lets every existing
    ``except SecretNotFoundError`` call site — which predates this
    function and is written against a backend-opaque contract (Dapr, AWS
    Secrets Manager, or a test double) — keep working without needing to
    know Dapr's specific error codes. Classifying here, once, instead of at
    each call site, is deliberate: those call sites (``credentials/agent.py``,
    ``credentials/resolver.py``) must stay backend-opaque per their own
    module contracts, and must not import from this private ``_dapr``
    adapter to make this distinction themselves.

    Deliberately narrower than :func:`is_dapr_transport_unavailable` for the
    5xx case: a bare 5xx status is NOT enough on its own to infer "still
    cold-starting" for the *secrets* API specifically, because Dapr also
    returns a plain 5xx (``ERR_SECRET_GET``) for a secret key that simply
    doesn't exist in an already-ready store (confirmed against a live
    sidecar — see :data:`_ERR_SECRET_STORES_NOT_CONFIGURED`'s docstring).
    Treating that as retryable would retry a permanently-missing secret for
    the full cold-start budget and then misreport it as a platform outage
    instead of "not found".

    ``ERR_SECRET_GET`` is "not found" only when its message also has the
    not-found shape (:data:`_SECRET_ABSENT_MESSAGE_RE`). Any other
    ``ERR_SECRET_GET`` is the store failing to answer, raised as a *retryable*
    :class:`SecretStoreError` carrying the cause. A known temporary failure
    (:data:`_SECRET_TRANSIENT_MESSAGE_RE`) is the
    :class:`SecretStoreTransientError` subtype, which callers retry rather
    than keep a probed value or route to the user. A permission denial for the
    calling identity (:data:`_SECRET_DENIED_MESSAGE_RE`, an IAM or KMS denial)
    is the :class:`SecretStoreAccessDeniedError` subtype: the store answered,
    and retrying cannot change the answer. Collapsing any of these to "not
    found" let single-key resolution send the ref-key itself as the password:
    an auth failure blamed on the user, plus a burned lockout attempt at the
    source.

    A 4xx (including Dapr's 403 ``ERR_PERMISSION_DENIED`` for a key outside
    the store's scoping policy), or a 5xx that carries neither the "not configured" nor the
    "get failed" code, is a definitive rejection (bad auth/binding/path) —
    never collapsed to "not found", since that would silently hide a real
    misconfiguration.
    """
    if isinstance(exc, httpx.TransportError):
        return SecretStoreUnavailableError(name, cause=exc)
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        if status >= 500:
            body = _dapr_secrets_error_body(exc) or {}
            code = body.get("errorCode")
            if code == _ERR_SECRET_STORES_NOT_CONFIGURED:
                return SecretStoreUnavailableError(
                    name, cause=_keyless_status_error(exc)
                )
            if code == _ERR_SECRET_GET:
                if _is_secret_absent_message(name, body.get("message")):
                    return SecretNotFoundError(name)
                if _is_secret_transient_message(name, body.get("message")):
                    return SecretStoreTransientError(
                        f"Secret store failed to return the secret: {_secret_error_detail(name, exc)}",
                        secret_name=name,
                        cause=_keyless_status_error(exc),
                        retryable=True,
                    )
                if _is_secret_denied_message(name, body.get("message")):
                    return SecretStoreAccessDeniedError(
                        f"Secret store denied access to the secret: {_secret_error_detail(name, exc)}",
                        secret_name=name,
                        cause=_keyless_status_error(exc),
                        retryable=False,
                    )
                return SecretStoreError(
                    f"Secret store failed to return the secret: {_secret_error_detail(name, exc)}",
                    secret_name=name,
                    cause=_keyless_status_error(exc),
                    retryable=True,
                )
        # A 4xx, or a 5xx that isn't either recognized code, is a definitive
        # rejection (bad auth/binding/path) — retrying the identical request
        # would fail identically every time, so mark it explicitly
        # non-retryable rather than inheriting the optimistic
        # DependencyUnavailableError default. This is a *wire-level* retry
        # hint (Temporal/observability), independent of
        # retry_past_dapr_cold_start — which dispatches on ColdStartRaceError
        # type, not this flag.
        return SecretStoreError(
            f"Failed to get secret: {_secret_error_detail(name, exc)}",
            secret_name=name,
            cause=_keyless_status_error(exc),
            retryable=False,
        )
    return SecretStoreError(
        f"Failed to get secret: {_secret_error_detail(name, exc)}",
        secret_name=name,
        cause=exc,
    )


class DaprSecretStore:
    """Dapr-backed secret store implementation."""

    def __init__(
        self,
        client: AsyncDaprClient,
        store_name: str = "secretstore",
    ) -> None:
        """Initialize the Dapr secret store.

        Args:
            client: Dapr client instance.
            store_name: Name of the Dapr secret store component.
        """
        self._client = client
        self._store_name = store_name

    async def get(self, name: str) -> str:
        """Get a secret via Dapr.

        Handles both Dapr response formats:

        * **Single-key** (default): ``{"secret-name": "{\"user\":\"u\",...}"}``
          — returns the JSON string value directly.
        * **Multi-key** (``multiValued: true`` in Dapr component config):
          ``{"user": "u", "pass": "p"}`` — serialises the dict as a JSON
          string so callers can ``msgspec.json.decode`` it uniformly.

        This mirrors v2's ``SecretStore._process_secret_data`` which
        handled both formats transparently.
        """
        try:
            result = await self._client.get_secret(
                store_name=self._store_name,
                key=name,
            )
            if not result:
                raise SecretNotFoundError(name)
            # Single-key: the secret name is a key in the response dict.
            # The value is the raw secret string (often a JSON blob).
            if name in result:
                return result[name]
            # Multi-key: Dapr returned individual key-value pairs
            # (e.g. {"username": "real", "password": "pw"}).
            # Serialise as JSON so the caller can parse uniformly.
            return msgspec.json.encode(result).decode()
        except SecretNotFoundError:
            raise
        # conformance: ignore[E004] re-raises as typed SecretStore(Unavailable)Error via the shared classifier; cause chain preserved
        except Exception as e:
            raise classify_secret_fetch_error(name, e) from e

    async def get_optional(self, name: str) -> str | None:
        """Get a secret via Dapr, returning None if not found."""
        try:
            return await self.get(name)
        # conformance: ignore[E004] intentional probe: SecretNotFoundError → None is the API contract
        except SecretNotFoundError:
            # conformance: ignore[E007] intentional probe; SecretNotFoundError → None is the documented API contract for get_optional
            return None

    async def get_bulk(self, names: list[str]) -> dict[str, str]:
        """Get multiple secrets via Dapr.

        Note:
            Assumes single-key-per-secret-name convention. If a Dapr secret
            contains multiple keys (e.g. ``{"db": {"user": "u", "pass": "p"}}``),
            only the first value is returned. Use ``get()`` for multi-key secrets.
        """
        try:
            result = await self._client.get_bulk_secret(store_name=self._store_name)
            bulk: dict[str, str] = {}
            for name in names:
                if name not in result:
                    continue
                inner = result[name]
                if len(inner) > 1:
                    logger.warning(
                        "Secret '%s' has %d keys; get_bulk() returns only the first value. "
                        "Use get() for multi-key secrets.",
                        name,
                        len(inner),
                    )
                bulk[name] = next(iter(inner.values()), "")
            return bulk
        # conformance: ignore[E004] re-raises as typed SecretStoreError with cause chain; traceback preserved
        except Exception as e:
            raise SecretStoreError(
                f"Failed to get bulk secrets: {e}",
                cause=e,
            ) from e

    async def list_names(self) -> list[str]:
        """List secret names via Dapr."""
        try:
            result = await self._client.get_bulk_secret(store_name=self._store_name)
            return list(result.keys())
        # conformance: ignore[E004] re-raises as typed SecretStoreError with cause chain; traceback preserved
        except Exception as e:
            raise SecretStoreError(
                f"Failed to list secrets: {e}",
                cause=e,
            ) from e


class DaprPubSub:
    """Dapr-backed pub/sub implementation."""

    def __init__(
        self,
        client: AsyncDaprClient,
        pubsub_name: str = "pubsub",
    ) -> None:
        """Initialize the Dapr pub/sub.

        Args:
            client: Dapr client instance.
            pubsub_name: Name of the Dapr pub/sub component.
        """
        self._client = client
        self._pubsub_name = pubsub_name

    async def publish(
        self,
        topic: str,
        data: dict[str, Any],
        *,
        metadata: dict[str, str] | None = None,
    ) -> None:
        """Publish a message via Dapr.

        Raises:
            NonJsonValueError: *data* holds a non-JSON value (``datetime``,
                ``Decimal``, ``NaN``...); raised before any request is sent.
            PubSubUnavailableError: The sidecar or the broker failed.
        """
        # Outside the try: a caller's bad value is not a broker outage (FND-5458).
        NonJsonValueError.check(data, target=topic, operation="publish")
        body = msgspec.json.encode(data).decode()
        try:
            await self._client.publish_event(
                pubsub_name=self._pubsub_name,
                topic=topic,
                data=body,
                metadata=metadata or {},
            )
        # conformance: ignore[E007] re-raises as typed PubSubUnavailableError with cause chain; no silent swallow
        # conformance: ignore[E004] re-raises immediately as typed PubSubUnavailableError; no information is discarded
        except Exception as e:
            raise PubSubUnavailableError(
                message=f"Failed to publish message: {e}",
                topic=topic,
                operation="publish",
                cause=e,
            ) from e

    @deprecated(
        "DaprPubSub.subscribe is deprecated and will be removed in v4.0.0. It never "
        "delivered a message: the handler is stored and nothing calls it. Declare a "
        "SubscriptionConfig (application_sdk.handler.contracts) and pass it to "
        "create_app_handler_service(subscriptions=...) instead."
    )
    async def subscribe(
        self,
        topic: str,
        handler: _MessageHandler,
    ) -> "DaprSubscription":
        """Deprecated: never delivers a message — removed in v4.0.0.

        The returned handle stores *handler* and nothing ever calls it. Dapr
        delivers pub/sub messages to HTTP routes the app serves, which the SDK
        builds from ``SubscriptionConfig`` entries passed to
        ``create_app_handler_service(subscriptions=...)``. Use that instead.
        """
        # The caller already got this method's warning; constructing the
        # (equally deprecated) handle would add a second one pointing at this
        # line rather than at the caller's.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            return DaprSubscription(topic, handler, self)


@deprecated(
    "DaprSubscription is deprecated and will be removed in v4.0.0. It never "
    "received a message; declare a SubscriptionConfig "
    "(application_sdk.handler.contracts) and pass it to "
    "create_app_handler_service(subscriptions=...) instead."
)
class DaprSubscription:
    """Deprecated: never receives a message — removed in v4.0.0.

    Returned by the deprecated ``DaprPubSub.subscribe``. It stores the handler
    and nothing ever calls it.
    """

    def __init__(
        self,
        topic: str,
        handler: _MessageHandler,
        pubsub: DaprPubSub,
    ) -> None:
        self._topic = topic
        self._handler = handler
        self._pubsub = pubsub
        self._active = True

    @property
    def topic(self) -> str:
        return self._topic

    @property
    def is_active(self) -> bool:
        return self._active

    async def unsubscribe(self) -> None:
        """Unsubscribe from the topic."""
        self._active = False


class DaprBinding:
    """Dapr-backed binding implementation."""

    def __init__(
        self,
        client: AsyncDaprClient,
        binding_name: str,
    ) -> None:
        """Initialize the Dapr binding.

        Args:
            client: Dapr client instance.
            binding_name: Name of the Dapr binding component.
        """
        self._client = client
        self._binding_name = binding_name

    @property
    def name(self) -> str:
        return self._binding_name

    async def invoke(
        self,
        operation: str,
        data: bytes | None = None,
        metadata: dict[str, str] | None = None,
    ) -> BindingResponse:
        """Invoke the binding via Dapr."""
        try:
            result = await self._client.invoke_binding(
                binding_name=self._binding_name,
                operation=operation,
                data=data or b"",
                metadata=metadata or {},
            )
            return BindingResponse(
                data=result.data if result.data else None,
                metadata=dict(result.metadata) if result.metadata else {},
            )
        # A payload the HTTP API cannot carry is the caller's own input error,
        # not a binding failure — wrapping it would bury the remedy.
        except DaprBinaryPayloadError:
            raise
        # conformance: ignore[E004] re-raises as typed BindingUnavailableError with cause chain; traceback preserved
        except Exception as e:
            # The Dapr error body is the only place the real cause lives at
            # default sidecar log levels; without it a customer's log shows a
            # bare 500 with no way to tell a rejected request from a blocked one.
            detail = dapr_error_detail(e)
            message = f"Failed to invoke binding: {type(e).__name__} {e}".rstrip()
            if detail:
                message = f"{message} ({detail})"
            raise BindingUnavailableError(
                message=message,
                binding_name=self._binding_name,
                operation=operation,
                cause=e,
            ) from e


# ---------------------------------------------------------------------------
# Dapr component registration check
# ---------------------------------------------------------------------------


@deprecated(
    "is_dapr_component_registered is deprecated; check "
    "`component_name in await get_dapr_component_types()` from "
    "application_sdk.infrastructure._dapr.http instead. Will be removed in v4.0.0."
)
async def is_dapr_component_registered(component_name: str) -> bool:
    """Return ``True`` if a Dapr component with *component_name* is registered.

    Uses the Dapr metadata API.  Returns ``False`` (conservatively) when the
    metadata call fails.
    """
    async with AsyncDaprClient() as client:
        try:
            metadata = await client.get_metadata()
            components = metadata.get(
                "components", metadata.get("registeredComponents", [])
            )
            return any(c.get("name") == component_name for c in components)
        except Exception:
            logger.warning(
                "Failed to read Dapr metadata for component %s; treating as unavailable",
                component_name,
                exc_info=True,
            )
            return False
