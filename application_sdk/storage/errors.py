"""Storage error classes.

Domain errors from the storage subsystem.  Each specialised class inherits
from the appropriate categorical leaf (first base, so ``category`` ClassVar
resolves there first) and from ``StorageError`` (second base, so
``except StorageError:`` domain-catch blocks keep working).

MRO convention: categorical leaf first, domain base second.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

from application_sdk import _deprecation
from application_sdk.errors import _legacy_codes
from application_sdk.errors._legacy_codes import ErrorCode
from application_sdk.errors.base import AppError, _LegacyErrorCodeMixin
from application_sdk.errors.categories import Audience, FailureCategory
from application_sdk.errors.leaves import (
    SDR_DISK_FULL_ACTION,
    AppPermissionDeniedError,
    AuthError,
    DataIntegrityError,
    DependencyUnavailableError,
    DiskFullError,
    InvalidInputError,
    NotFoundError,
    PreconditionError,
    SdrDiskFullError,
)

__all__ = [
    "DeploymentObjectStoreMissingError",
    "ObjectStoreNotProvidedError",
    "ObjectStorePreflightError",
    "ObjectStorePreflightUnavailableError",
    "SdrStorageDiskFullError",
    "StorageAuthError",
    "StorageBindingBrokenError",
    "StorageBindingNotFoundError",
    "StorageBucketRelocationError",
    "StorageConfigError",
    "StorageDiskFullError",
    "StorageEmptyUploadError",
    "StorageError",
    "StorageGatewayAuthUnavailableError",
    "StorageGatewayNoRouteError",
    "StorageHandoffIncompleteError",
    "StorageIntegrityError",
    "StorageNotFoundError",
    "StorageObjectTooLargeError",
    "StoragePermissionError",
    "UnplaceableDeclaredFileError",
    "UnsafeUploadPathError",
]


def _init_storage_evidence(
    err: StorageError,
    *,
    key: str | None = None,
    target: str | None = None,
    http_status: int | None = None,
    provider_code: str | None = None,
    error_code: ErrorCode | None = None,
) -> None:
    """Set the shared storage evidence fields on *err*.

    ``StorageError.__init__`` calls it, and so does every ``Storage*`` class
    whose constructor takes different evidence and so keeps its own
    ``__init__``. When each class hand-copied this block, ``service`` and
    ``target`` were never set on any of them: they are fields of the
    categorical parent, so ``to_failure_details()`` emitted them as ``null``
    on every storage failure. Centralising the assignment means a field added
    here reaches every subclass at once. (FND-957)

    ``service`` is a constant for this whole module, matching the convention
    :class:`~application_sdk.errors.leaves.ObjectStoreReadError` and
    :class:`~application_sdk.errors.leaves.ObjectStoreDownloadError` already
    use.

    Note on ``target``: pass a store-and-key identity such as
    ``gs://bucket/prefix/key``, never a raw request URL. ``redact_secrets``
    strips ``X-Goog-Credential=`` but not ``X-Goog-Signature=``, so a signed
    URL placed here would put bearer-equivalent material on the wire.
    """
    err.service = "object_store"
    err.target = target
    err.key = key
    err.http_status = http_status
    err.provider_code = provider_code
    err._set_legacy_error_code(error_code)


@dataclass(kw_only=True)
class StorageError(_LegacyErrorCodeMixin, DependencyUnavailableError):
    """Generic storage-subsystem failure (category=DEPENDENCY_UNAVAILABLE).

    Use more specific subclasses when the failure mode is known.

    A subclass whose constructor takes the same arguments delegates to this
    ``__init__`` in one call instead of copying its body; with a categorical
    leaf first in its bases it also sets ``_CATEGORICAL_BASE`` to that leaf.
    It restates the signature rather than inheriting it: a leaf first in the
    MRO, or the ``@dataclass`` decorator itself, would otherwise supply a
    generated keyword-only ``__init__``, and the surface gate and capability
    manifest read signatures from the class body. ``tests/unit/storage/
    test_storage_failure_evidence.py`` checks the base matches the category.
    """

    key: str | None = None
    # The backend's own verdict, parsed from the driver error by
    # ``_storage_classify.http_evidence``. Before FND-957 the status existed
    # only inside the free-text cause, so no consumer could branch on it —
    # and the cause was usually truncated before it arrived.
    http_status: int | None = None
    provider_code: str | None = None

    code: ClassVar[str] = "DEPENDENCY_UNAVAILABLE_STORAGE"
    _STR_FIELDS: ClassVar[tuple[tuple[str, str], ...]] = (
        ("key", "key"),
        ("http_status", "http_status"),
        ("provider_code", "provider_code"),
    )
    #: The categorical leaf whose generated ``__init__`` this one runs.
    _CATEGORICAL_BASE: ClassVar[type[AppError]] = DependencyUnavailableError

    # Intentional: dataclass fields define the wire-evidence schema; custom __init__ preserves positional-message compat.
    def __init__(
        self,
        message: str,
        *,
        key: str | None = None,
        cause: Exception | None = None,
        error_code: ErrorCode | None = None,
        suggested_action: str | None = None,
        target: str | None = None,
        http_status: int | None = None,
        provider_code: str | None = None,
    ) -> None:
        self._CATEGORICAL_BASE.__init__(
            self, message=message, cause=cause, suggested_action=suggested_action
        )
        _init_storage_evidence(
            self,
            key=key,
            target=target,
            http_status=http_status,
            provider_code=provider_code,
            error_code=error_code,
        )


@dataclass(kw_only=True)
class StorageBucketRelocationError(StorageError):
    """A write was rejected because the bucket is being relocated.

    GCS rejects multipart upload *initiation* for the whole window of a
    dual-/multi-region bucket relocation (HTTP 400 ``PreconditionFailed``
    naming the relocation) while plain single-request PUTs keep working. The
    condition is temporary and entirely platform-side — no credential,
    permission, or connector change fixes it — so it carries its own code
    (the single definition; the preflight gate's storage check imports it as
    its block stamp) instead of the generic
    ``DEPENDENCY_UNAVAILABLE_STORAGE``, and a remediation hint saying to retry
    after the relocation finishes.
    """

    code: ClassVar[str] = "DEPENDENCY_UNAVAILABLE_STORAGE_RELOCATION"

    def __init__(
        self,
        message: str,
        *,
        key: str | None = None,
        cause: Exception | None = None,
        error_code: ErrorCode | None = None,
        suggested_action: str | None = None,
        target: str | None = None,
        http_status: int | None = None,
        provider_code: str | None = None,
    ) -> None:
        StorageError.__init__(
            self,
            message,
            key=key,
            cause=cause,
            error_code=error_code,
            suggested_action=suggested_action,
            target=target,
            http_status=http_status,
            provider_code=provider_code,
        )


@dataclass(kw_only=True)
class StorageGatewayAuthUnavailableError(StorageError):
    """A request was rejected by the object-store gateway's own auth backend.

    Atlan's ``/api/blobstorage`` proxy verifies SigV4 by looking the signing
    key's secret up in Keycloak on every request. The Kong plugin that does
    this (``kong-plugins/s3proxy-signature-verification``) maps *every* failure
    of that lookup — including its own 30s context timeout — onto
    ``401 {"code": 1005, "error": "Invalid Client"}``. The client therefore
    sees a credential rejection for a condition that has nothing to do with its
    credentials: the gateway could not reach the identity provider.

    The distinction is not cosmetic. The signing key is a static Keycloak
    client id/secret pair, so a genuinely wrong credential fails on the very
    first request a deployment makes — the SDR preflight probe at startup, long
    before any artifact moves. A 1005 arriving mid-run, after that probe
    passed, is the gateway being unavailable rather than the connector being
    unauthorised, and the remediation is to wait it out, not to rotate
    anything.

    Carries its own code instead of the generic
    ``DEPENDENCY_UNAVAILABLE_STORAGE`` so an operator reading the envelope is
    not sent to re-issue working credentials. Retryable, like every other
    ``StorageError``. (FND-2076)
    """

    code: ClassVar[str] = "DEPENDENCY_UNAVAILABLE_STORAGE_GATEWAY_AUTH"

    def __init__(
        self,
        message: str,
        *,
        key: str | None = None,
        cause: Exception | None = None,
        error_code: ErrorCode | None = None,
        suggested_action: str | None = None,
        target: str | None = None,
        http_status: int | None = None,
        provider_code: str | None = None,
    ) -> None:
        StorageError.__init__(
            self,
            message,
            key=key,
            cause=cause,
            error_code=error_code,
            suggested_action=suggested_action,
            target=target,
            http_status=http_status,
            provider_code=provider_code,
        )


@dataclass(kw_only=True)
class StorageGatewayNoRouteError(StorageError):
    """The object-store gateway answered 404 because its route table is not loaded yet.

    A gateway instance that joins the load balancer before its routes have
    synced answers every request with ``404 {"message":"no Route matched with
    those values"}`` for a few seconds. Nothing is missing: the object, the
    bucket and the credentials are all fine, and the next gateway instance
    would have accepted the same request. The condition is transient, so this
    is retryable like every other ``StorageError``.

    It exists so an operator is not told a key or bucket is absent, which is
    what a bare 404 reads as. ``_storage_classify.is_not_found`` excludes this answer, so
    the read path (``download_file``, ``exists``, ``get_file_meta``,
    ``_get_bytes``, ``delete``) raises it rather than reporting the key
    missing, and ``upload_file`` raises it once its own retries are spent.
    """

    code: ClassVar[str] = "DEPENDENCY_UNAVAILABLE_STORAGE_GATEWAY_NO_ROUTE"

    def __init__(
        self,
        message: str,
        *,
        key: str | None = None,
        cause: Exception | None = None,
        error_code: ErrorCode | None = None,
        suggested_action: str | None = None,
        target: str | None = None,
        http_status: int | None = None,
        provider_code: str | None = None,
    ) -> None:
        StorageError.__init__(
            self,
            message,
            key=key,
            cause=cause,
            error_code=error_code,
            suggested_action=suggested_action,
            target=target,
            http_status=http_status,
            provider_code=provider_code,
        )


@dataclass(kw_only=True)
class StorageNotFoundError(NotFoundError, StorageError):
    """Object or key not found in the store.

    Categorical parent is ``NotFoundError`` (category=NOT_FOUND); domain
    parent is ``StorageError`` so ``except StorageError:`` still catches.
    """

    code: ClassVar[str] = "NOT_FOUND_STORAGE"
    # conformance: ignore[P002] the AppError parents disagree; declared so base order cannot pick it
    category: ClassVar[FailureCategory] = FailureCategory.NOT_FOUND
    default_retryable: ClassVar[bool] = False
    audience: ClassVar[Audience] = Audience.USER
    _CATEGORICAL_BASE: ClassVar[type[AppError]] = NotFoundError

    def __init__(
        self,
        message: str,
        *,
        key: str | None = None,
        cause: Exception | None = None,
        error_code: ErrorCode | None = None,
        suggested_action: str | None = None,
        target: str | None = None,
        http_status: int | None = None,
        provider_code: str | None = None,
    ) -> None:
        StorageError.__init__(
            self,
            message,
            key=key,
            cause=cause,
            error_code=error_code,
            suggested_action=suggested_action,
            target=target,
            http_status=http_status,
            provider_code=provider_code,
        )


@dataclass(kw_only=True)
class StoragePermissionError(AppPermissionDeniedError, StorageError):
    """Bucket or object access denied.

    Categorical parent is ``AppPermissionDeniedError`` (category=PERMISSION);
    domain parent is ``StorageError``.
    """

    code: ClassVar[str] = "PERMISSION_STORAGE"
    # conformance: ignore[P002] the AppError parents disagree; declared so base order cannot pick it
    category: ClassVar[FailureCategory] = FailureCategory.PERMISSION
    default_retryable: ClassVar[bool] = False
    audience: ClassVar[Audience] = Audience.USER
    _CATEGORICAL_BASE: ClassVar[type[AppError]] = AppPermissionDeniedError

    def __init__(
        self,
        message: str,
        *,
        key: str | None = None,
        cause: Exception | None = None,
        error_code: ErrorCode | None = None,
        suggested_action: str | None = None,
        target: str | None = None,
        http_status: int | None = None,
        provider_code: str | None = None,
    ) -> None:
        StorageError.__init__(
            self,
            message,
            key=key,
            cause=cause,
            error_code=error_code,
            suggested_action=suggested_action,
            target=target,
            http_status=http_status,
            provider_code=provider_code,
        )


@dataclass(kw_only=True)
class StorageAuthError(AuthError, StoragePermissionError):
    """The store rejected the credential itself (HTTP 401).

    Categorical parent is ``AuthError`` (category=AUTH): a 401 means the store
    could not authenticate the caller at all — a wrong secret, an expired
    token, a client secret ID pasted where the secret value belongs — which is
    a different fix from the 403 "authenticated but not allowed" that
    :class:`StoragePermissionError` reports. ``StoragePermissionError`` is the
    second base so ``except StoragePermissionError:`` blocks written before
    the split keep catching both.
    """

    code: ClassVar[str] = "AUTH_STORAGE"
    # conformance: ignore[P002] the AppError parents disagree; declared so base order cannot pick it
    category: ClassVar[FailureCategory] = FailureCategory.AUTH
    default_retryable: ClassVar[bool] = False
    audience: ClassVar[Audience] = Audience.USER
    _CATEGORICAL_BASE: ClassVar[type[AppError]] = AuthError

    def __init__(
        self,
        message: str,
        *,
        key: str | None = None,
        cause: Exception | None = None,
        error_code: ErrorCode | None = None,
        suggested_action: str | None = None,
        target: str | None = None,
        http_status: int | None = None,
        provider_code: str | None = None,
    ) -> None:
        StorageError.__init__(
            self,
            message,
            key=key,
            cause=cause,
            error_code=error_code,
            suggested_action=suggested_action,
            target=target,
            http_status=http_status,
            provider_code=provider_code,
        )


@dataclass(kw_only=True)
class StorageConfigError(InvalidInputError, StorageError):
    """Storage configuration is invalid (e.g., missing bucket name).

    Categorical parent is ``InvalidInputError`` (category=INVALID_INPUT);
    domain parent is ``StorageError``.
    """

    code: ClassVar[str] = "INVALID_INPUT_STORAGE_CONFIG"
    # conformance: ignore[P002] the AppError parents disagree; declared so base order cannot pick it
    category: ClassVar[FailureCategory] = FailureCategory.INVALID_INPUT
    default_retryable: ClassVar[bool] = False
    audience: ClassVar[Audience] = Audience.USER
    _CATEGORICAL_BASE: ClassVar[type[AppError]] = InvalidInputError

    def __init__(
        self,
        message: str,
        *,
        key: str | None = None,
        cause: Exception | None = None,
        error_code: ErrorCode | None = None,
        suggested_action: str | None = None,
        target: str | None = None,
        http_status: int | None = None,
        provider_code: str | None = None,
    ) -> None:
        StorageError.__init__(
            self,
            message,
            key=key,
            cause=cause,
            error_code=error_code,
            suggested_action=suggested_action,
            target=target,
            http_status=http_status,
            provider_code=provider_code,
        )


@dataclass(kw_only=True)
class StorageBindingNotFoundError(StorageConfigError):
    """No Dapr component with the given name exists in the components directory.

    Subclass of ``StorageConfigError`` so existing ``except StorageConfigError:``
    catch blocks keep working.  Use this type specifically to distinguish
    "component absent" from other configuration errors (e.g. wrong binding type).
    """

    code: ClassVar[str] = "INVALID_INPUT_STORAGE_BINDING_NOT_FOUND"
    _STR_FIELDS: ClassVar[tuple[tuple[str, str], ...]] = (
        ("binding_name", "binding_name"),
    )
    binding_name: str | None = None

    def __init__(
        self,
        message: str,
        *,
        binding_name: str | None = None,
        cause: Exception | None = None,
        error_code: ErrorCode | None = None,
    ) -> None:
        StorageConfigError.__init__(
            self, message=message, cause=cause, error_code=error_code
        )
        self.binding_name = binding_name


@dataclass(kw_only=True)
class DeploymentObjectStoreMissingError(StorageBindingNotFoundError):
    """The deployment object-store Dapr component is absent at startup.

    The SDK requires the deployment object store: every app reads and writes
    artifacts, credential files and observability exports through it.  The
    atlan-app chart omits the component when the app's contract sets
    ``deploy.dapr.objectstore = false``, so the fix lives in the app's
    contract, not in the customer's configuration — hence ``APP_OWNER``
    rather than the ``USER`` audience the parent inherits from
    ``StorageConfigError``.

    Subclass of ``StorageBindingNotFoundError`` so existing
    ``except StorageBindingNotFoundError:`` / ``except StorageConfigError:``
    catch blocks keep working.
    """

    code: ClassVar[str] = "INVALID_INPUT_STORAGE_DEPLOYMENT_OBJECTSTORE_MISSING"
    audience: ClassVar[Audience] = Audience.APP_OWNER

    def __init__(
        self,
        message: str,
        *,
        binding_name: str | None = None,
        cause: Exception | None = None,
        error_code: ErrorCode | None = None,
    ) -> None:
        StorageBindingNotFoundError.__init__(
            self,
            message,
            binding_name=binding_name,
            cause=cause,
            error_code=error_code,
        )
        self.suggested_action = (
            "Set deploy.dapr.objectstore to true in the app contract "
            "(dapr { objectstore = true } in contract/app.pkl), regenerate "
            "atlan.yaml and redeploy."
        )


@dataclass(kw_only=True)
class StorageBindingBrokenError(StorageConfigError):
    """Dapr component YAML exists but has unresolvable configuration.

    Raised when a component is found but contains template placeholders
    (e.g. ``{{tenant}}``) or ``secretKeyRef`` entries whose env vars are
    absent.  Subclass of ``StorageConfigError`` so ``except StorageConfigError:``
    catch blocks keep working.  Distinct from ``StorageBindingNotFoundError``
    (component absent) so callers can treat "broken but present" as "absent"
    in optional contexts.
    """

    code: ClassVar[str] = "INVALID_INPUT_STORAGE_BINDING_BROKEN"
    _STR_FIELDS: ClassVar[tuple[tuple[str, str], ...]] = (
        ("binding_name", "binding_name"),
        ("broken_fields", "broken_fields"),
    )
    binding_name: str | None = None
    broken_fields: list[str] | None = None

    def __init__(
        self,
        message: str,
        *,
        binding_name: str | None = None,
        broken_fields: list[str] | None = None,
        cause: Exception | None = None,
        error_code: ErrorCode | None = None,
    ) -> None:
        StorageConfigError.__init__(
            self, message=message, cause=cause, error_code=error_code
        )
        self.binding_name = binding_name
        self.broken_fields = broken_fields or []


@dataclass(kw_only=True)
class UnsafeUploadPathError(InvalidInputError):
    """Upload path is blocked — sensitive path, traversal, or user-defined block list."""

    code: ClassVar[str] = "INVALID_INPUT_UPLOAD_PATH_UNSAFE"
    message: str = "Upload path blocked"
    field: str | None = "path"
    unsafe_path: str | None = None


@dataclass(kw_only=True)
class ObjectStoreNotProvidedError(PreconditionError):
    """No object store is available — must pass store= or configure infrastructure."""

    code: ClassVar[str] = "PRECONDITION_OBJECT_STORE_NOT_PROVIDED"
    message: str = (
        "No ObjectStore provided and no infrastructure storage is configured. "
        "Pass store= explicitly or call set_infrastructure() with a storage store."
    )
    resource: str | None = "object_store"


@dataclass(kw_only=True)
class StorageEmptyUploadError(DataIntegrityError, StorageError):
    """Directory upload found zero files when raise_on_empty=True.

    Categorical parent is ``DataIntegrityError`` (category=DATA_INTEGRITY,
    audience=APP_OWNER, retryable=False); domain parent is ``StorageError``
    so ``except StorageError:`` catch blocks still fire.
    """

    code: ClassVar[str] = "DATA_INTEGRITY_STORAGE_EMPTY_UPLOAD"
    # conformance: ignore[P002] the AppError parents disagree; declared so base order cannot pick it
    category: ClassVar[FailureCategory] = FailureCategory.DATA_INTEGRITY
    default_retryable: ClassVar[bool] = False
    audience: ClassVar[Audience] = Audience.APP_OWNER
    _STR_FIELDS: ClassVar[tuple[tuple[str, str], ...]] = (("local_path", "local_path"),)

    local_path: str | None = None

    def __init__(
        self,
        message: str,
        *,
        local_path: str | None = None,
        cause: Exception | None = None,
        error_code: ErrorCode | None = None,
    ) -> None:
        DataIntegrityError.__init__(self, message=message, cause=cause)
        self.local_path = local_path
        _init_storage_evidence(self, error_code=error_code)


@dataclass(kw_only=True)
class StorageObjectTooLargeError(InvalidInputError, StorageError):
    """An in-memory read met an object larger than its ``max_bytes`` cap.

    Raised by :func:`~application_sdk.storage.ops.get_bytes` and
    :func:`~application_sdk.storage.ops.get_json` before the body is read,
    so the object is never held in memory. Those readers are for small
    objects (markers, configs, sidecars); a file belongs on
    ``download_file`` / ``download_file_chunked``, which stream to disk under
    the transfer memory budget.

    The caller's code chose the reader, so it routes to ``APP_OWNER`` and is
    not retried: the same object fails the same way every time. Categorical
    parent is ``InvalidInputError``; domain parent is ``StorageError`` so
    ``except StorageError:`` catch blocks still fire.

    Attributes:
        key: Object-store key that was read.
        size: The object's size in bytes, as the store reported it.
        max_bytes: The cap the call ran with.
    """

    code: ClassVar[str] = "INVALID_INPUT_STORAGE_OBJECT_TOO_LARGE"
    # conformance: ignore[P002] the AppError parents disagree; declared so base order cannot pick it
    category: ClassVar[FailureCategory] = FailureCategory.INVALID_INPUT
    default_retryable: ClassVar[bool] = False
    audience: ClassVar[Audience] = Audience.APP_OWNER
    _STR_FIELDS: ClassVar[tuple[tuple[str, str], ...]] = (
        ("size", "size"),
        ("max_bytes", "max_bytes"),
    )

    constraint: str | None = "max_bytes"
    size: int | None = None
    max_bytes: int | None = None

    def __init__(
        self,
        message: str,
        *,
        key: str | None = None,
        size: int | None = None,
        max_bytes: int | None = None,
        cause: Exception | None = None,
        error_code: ErrorCode | None = None,
    ) -> None:
        InvalidInputError.__init__(
            self,
            message=message,
            cause=cause,
            field="max_bytes",
            constraint="max_bytes",
            value_summary=None if size is None else f"{size} bytes",
        )
        self.size = size
        self.max_bytes = max_bytes
        _init_storage_evidence(self, key=key, error_code=error_code)


@dataclass(kw_only=True)
class StorageIntegrityError(DataIntegrityError, StorageError):
    """Transferred bytes do not match the digest recorded for them (FND-306).

    Raised by the transfer primitives when a file fails content validation:

    * **Download** — the downloaded bytes hash to something other than the
      ``{key}.sha256`` sidecar the producer wrote. Either the object in the
      store is corrupt at source (a producer that died mid-write, e.g. on
      ``ENOSPC``) or it was rewritten with content that no longer matches its
      sidecar.
    * **Upload** — the local file shrank while it was being read, so the bytes
      that landed in the store are a truncated prefix of the artifact the
      caller asked to upload.

    Non-retryable by design: a byte-stable corrupt input fails identically on
    every attempt, so burning the retry budget on it only delays the real
    signal and misattributes the failure to the consumer. Re-running the
    *producing* step is the remediation.

    Categorical parent is ``DataIntegrityError`` (category=DATA_INTEGRITY,
    audience=APP_OWNER, retryable=False); domain parent is ``StorageError``
    so ``except StorageError:`` catch blocks still fire.

    Attributes:
        key: Object-store key that failed validation.
        local_path: Local file the bytes were read from / written to.
        check: Which validation failed — ``"digest"`` (content does not match
            the recorded SHA-256) or ``"local_size"`` (source file shrank
            mid-upload).
        expectation: Digest the producer recorded, or the expected byte count.
        observed: Digest actually computed, or the observed byte count.
    """

    code: ClassVar[str] = "DATA_INTEGRITY_STORAGE_TRANSFER"
    # conformance: ignore[P002] the AppError parents disagree; declared so base order cannot pick it
    category: ClassVar[FailureCategory] = FailureCategory.DATA_INTEGRITY
    default_retryable: ClassVar[bool] = False
    audience: ClassVar[Audience] = Audience.APP_OWNER
    _STR_FIELDS: ClassVar[tuple[tuple[str, str], ...]] = (
        ("key", "key"),
        ("local_path", "local_path"),
        ("check", "check"),
        ("expectation", "expected"),
        ("observed", "observed"),
    )

    local_path: str | None = None
    check: str | None = None

    def __init__(
        self,
        message: str,
        *,
        key: str | None = None,
        local_path: str | None = None,
        check: str | None = None,
        expectation: str | None = None,
        observed: str | None = None,
        cause: Exception | None = None,
        error_code: ErrorCode | None = None,
    ) -> None:
        DataIntegrityError.__init__(
            self,
            message=message,
            cause=cause,
            expectation=expectation,
            observed=observed,
            location=key,
        )
        self.local_path = local_path
        self.check = check
        _init_storage_evidence(self, key=key, error_code=error_code)


@dataclass(kw_only=True)
class ObjectStorePreflightError(PreconditionError, StorageError):
    """One or more object stores failed the SDR boot-time access preflight.

    Raised by ``application_sdk.storage.preflight.verify_object_store_access``
    when SDR mode is active (``ENABLE_ATLAN_UPLOAD=true``) and at least one
    configured store fails a write→read→delete round-trip probe, or when the
    upstream Atlan store is absent.

    The ``message`` contains a human-readable, per-store failure summary
    intended for an operator reading container logs.  ``failure_count`` is
    the number of individual store failures found.

    The categorical parent is ``PreconditionError`` (category PRECONDITION):
    the probe runs once at boot and the process exits, so nothing retries the
    same call, and a missing binding or a wrong credential only clears once
    the store configuration changes. ``StorageError`` stays a parent so
    ``except StorageError`` still catches it. When every failed store failed
    only transiently, :class:`ObjectStorePreflightUnavailableError` is raised
    instead.
    """

    code: ClassVar[str] = "PRECONDITION_STORAGE_PREFLIGHT"
    # conformance: ignore[P002] the AppError parents disagree; declared so base order cannot pick it
    category: ClassVar[FailureCategory] = FailureCategory.PRECONDITION
    default_retryable: ClassVar[bool] = False
    audience: ClassVar[Audience] = Audience.APP_OWNER
    _CATEGORICAL_BASE: ClassVar[type[AppError]] = PreconditionError
    # The message already holds the full per-store report, one line per store.
    _STR_FIELDS: ClassVar[tuple[tuple[str, str], ...]] = ()

    failure_count: int = 0

    def __init__(
        self,
        message: str,
        *,
        failure_count: int = 0,
        cause: Exception | None = None,
        error_code: ErrorCode | None = None,
    ) -> None:
        StorageError.__init__(self, message=message, cause=cause, error_code=error_code)
        self.failure_count = failure_count


@dataclass(kw_only=True)
class ObjectStorePreflightUnavailableError(ObjectStorePreflightError):
    """The SDR boot-time access preflight failed, and only transiently.

    Raised by ``verify_object_store_access`` in place of
    :class:`ObjectStorePreflightError` when every failed store failed for a
    reason a later attempt may clear: a probe timeout, an unclassified
    connectivity failure, or a bucket relocation in progress. No binding is
    missing and no store denied the credentials, so no configuration change
    is known to be needed, and the category is DEPENDENCY_UNAVAILABLE. If any
    store failed for a configuration or credential reason, the whole report
    is the PRECONDITION parent, because that store needs a change whatever
    the others did.

    A subclass of :class:`ObjectStorePreflightError`, so
    ``except ObjectStorePreflightError`` still catches it.
    """

    code: ClassVar[str] = "DEPENDENCY_UNAVAILABLE_STORAGE_PREFLIGHT"
    # conformance: ignore[P002] declared so the parent's PRECONDITION identity cannot leak in
    category: ClassVar[FailureCategory] = FailureCategory.DEPENDENCY_UNAVAILABLE
    default_retryable: ClassVar[bool] = True
    audience: ClassVar[Audience] = Audience.APP_OWNER
    _CATEGORICAL_BASE: ClassVar[type[AppError]] = DependencyUnavailableError

    # Restated so the capability manifest and the surface gate read the
    # signature from this class body (see ``StorageError``).
    def __init__(
        self,
        message: str,
        *,
        failure_count: int = 0,
        cause: Exception | None = None,
        error_code: ErrorCode | None = None,
    ) -> None:
        ObjectStorePreflightError.__init__(
            self,
            message,
            failure_count=failure_count,
            cause=cause,
            error_code=error_code,
        )


@dataclass(kw_only=True)
class StorageHandoffIncompleteError(DataIntegrityError, StorageError):
    """A producer's declared outputs are not all present in the store (FND-1790).

    Raised by :meth:`~application_sdk.app.base.App.verify_refs` when the
    ``FileReference`` list a step declared does not check out against the
    store: an object is missing, or it resolves outside the prefix the
    step is about to hand downstream.

    Why this is fatal rather than a warning: the prefix is what the next
    stage walks, and a walk cannot tell a short tree from a small one.
    Publishing a short ``transformed/`` tree does not fail — it diffs the
    tenant against a subset and archives everything the walk missed. The
    only place the shortfall is still visible is here, against the
    producer's own declaration, so this is where the run has to stop.

    Non-retryable: the objects were either written or they were not, and
    a re-check finds the same store state. Re-running the *producing*
    step is the remediation.

    Categorical parent is ``DataIntegrityError`` (category=DATA_INTEGRITY,
    audience=APP_OWNER, retryable=False); domain parent is ``StorageError``
    so ``except StorageError:`` catch blocks still fire.

    Attributes:
        missing_keys: Declared keys with no object behind them in the
            store.  A ref that carried no ``storage_path`` at all appears
            here as ``"<no storage_path>"``.
        outside_prefix_keys: Declared keys that exist but sit outside
            *prefix*, so a consumer walking *prefix* would never reach
            them.
        prefix: The prefix the refs were checked against.
        declared_count: How many refs the producer declared.
    """

    code: ClassVar[str] = "DATA_INTEGRITY_STORAGE_HANDOFF_INCOMPLETE"
    # conformance: ignore[P002] the AppError parents disagree; declared so base order cannot pick it
    category: ClassVar[FailureCategory] = FailureCategory.DATA_INTEGRITY
    default_retryable: ClassVar[bool] = False
    audience: ClassVar[Audience] = Audience.APP_OWNER
    _STR_FIELDS: ClassVar[tuple[tuple[str, str], ...]] = (
        ("missing_keys", "missing"),
        ("outside_prefix_keys", "outside_prefix"),
    )

    missing_keys: list[str] | None = None
    outside_prefix_keys: list[str] | None = None
    declared_count: int = 0

    def __init__(
        self,
        message: str,
        *,
        missing_keys: list[str] | None = None,
        outside_prefix_keys: list[str] | None = None,
        prefix: str | None = None,
        declared_count: int = 0,
        cause: Exception | None = None,
        error_code: ErrorCode | None = None,
    ) -> None:
        DataIntegrityError.__init__(
            self,
            message=message,
            cause=cause,
            expectation=f"{declared_count} declared object(s) present under {prefix or '<any prefix>'}",
            observed=(
                f"{len(missing_keys or [])} missing, "
                f"{len(outside_prefix_keys or [])} outside prefix"
            ),
            location=prefix,
        )
        self.missing_keys = missing_keys or []
        self.outside_prefix_keys = outside_prefix_keys or []
        self.declared_count = declared_count
        _init_storage_evidence(self, key=prefix, error_code=error_code)


@dataclass(kw_only=True)
class UnplaceableDeclaredFileError(InvalidInputError, StorageError):
    """``upload_refs`` cannot work out where a declared file belongs (FND-1790).

    The entry carries no ``label`` and its ``storage_path`` does not sit under
    the ``source_prefix`` given, so there is nothing to name it by at the
    destination.

    ``InvalidInputError`` defaults to ``USER`` because bad input usually comes
    from whoever supplied it. Here it does not: the declaration is assembled by
    connector code, never by an end user, so this leaf picks ``APP_OWNER`` as
    the base class docstring instructs. Nothing a customer can change fixes it.

    Deliberately an error rather than a fallback. A rule that recovers the
    entity segment from a four-ref declaration and drops it from a one-ref one
    would deliver a differently-shaped tree on exactly the small runs nobody
    inspects — the same class of silent reshaping ``upload_refs`` exists to
    stop.

    Attributes:
        storage_path: The declared ref's key.
        source_prefix: The prefix it was checked against.
    """

    code: ClassVar[str] = "INVALID_INPUT_UNPLACEABLE_DECLARED_FILE"
    # conformance: ignore[P002] the AppError parents disagree; declared so base order cannot pick it
    category: ClassVar[FailureCategory] = FailureCategory.INVALID_INPUT
    default_retryable: ClassVar[bool] = False
    audience: ClassVar[Audience] = Audience.APP_OWNER
    # The message already names the path; ``key`` repeats it.
    _STR_FIELDS: ClassVar[tuple[tuple[str, str], ...]] = ()

    storage_path: str | None = None
    source_prefix: str | None = None

    def __init__(
        self,
        message: str,
        *,
        storage_path: str | None = None,
        source_prefix: str | None = None,
        cause: Exception | None = None,
        error_code: ErrorCode | None = None,
    ) -> None:
        InvalidInputError.__init__(
            self,
            message=message,
            cause=cause,
            field="files",
            constraint="DeclaredFile.label or a matching UploadRefsInput.source_prefix",
        )
        self.storage_path = storage_path
        self.source_prefix = source_prefix
        _init_storage_evidence(self, key=storage_path, error_code=error_code)


@dataclass(kw_only=True)
class StorageDiskFullError(DiskFullError, StorageError):
    """A download could not be written because the local volume is full.

    A ``DiskFullError`` (code ``RESOURCE_EXHAUSTED_DISK_FULL``, retryable,
    audience platform): the fix is the volume, not the object store. It is also
    a ``StorageError``, so ``except StorageError:`` blocks and the fan-out
    unwrapping in ``_run_bounded`` keep working, as with every other typed
    storage error.

    Attributes:
        key: Object-store key being downloaded.
    """

    # The same value as DiskFullError's, declared here as the typed-error
    # prescription requires: consumers that classify a full disk by this code
    # (alerting, RCA tooling) must match both classes.
    code: ClassVar[str] = "RESOURCE_EXHAUSTED_DISK_FULL"
    # conformance: ignore[P002] the AppError parents disagree; declared so base order cannot pick it
    category: ClassVar[FailureCategory] = FailureCategory.RESOURCE_EXHAUSTED

    def __init__(
        self,
        message: str,
        *,
        key: str | None = None,
        path: str | None = None,
        operation: str | None = None,
        required_bytes: int | None = None,
        free_bytes: int | None = None,
        limit: str | None = None,
        observed: str | None = None,
        cause: Exception | None = None,
        error_code: ErrorCode | None = None,
    ) -> None:
        DiskFullError.__init__(
            self,
            message=message,
            path=path,
            operation=operation,
            required_bytes=required_bytes,
            free_bytes=free_bytes,
            limit=limit,
            observed=observed,
            cause=cause,
        )
        _init_storage_evidence(self, key=key, error_code=error_code)

    @classmethod
    def from_disk_full(
        cls, exc: DiskFullError, *, key: str | None = None
    ) -> StorageDiskFullError:
        """The same failure as *exc*, now also a ``StorageError`` naming *key*.

        An SDR agent's disk-full stays an SDR one, so the re-wrap does not
        hand the customer's host volume back to the platform.
        """
        target = (
            SdrStorageDiskFullError
            if isinstance(exc, SdrDiskFullError)
            and not issubclass(cls, SdrDiskFullError)
            else cls
        )
        return target(
            exc.message,
            key=key,
            path=exc.path,
            operation=exc.operation,
            required_bytes=exc.required_bytes,
            free_bytes=exc.free_bytes,
            limit=exc.limit,
            observed=exc.observed,
            cause=exc.cause,
        )


@dataclass(kw_only=True, init=False)
class SdrStorageDiskFullError(SdrDiskFullError, StorageDiskFullError):
    """A ``StorageDiskFullError`` raised on a Self-Deployed Runtime agent.

    Routed to the customer, like :class:`SdrDiskFullError`, and still a
    ``StorageError`` naming the key. :meth:`StorageDiskFullError.from_disk_full`
    picks it for an SDR disk-full, so the re-wrap in the download paths keeps
    the owner the raise site chose.
    """

    # Restated from DiskFullError: one code for every disk-full variant.
    code: ClassVar[str] = "RESOURCE_EXHAUSTED_DISK_FULL"
    audience: ClassVar[Audience] = Audience.USER

    # Declared here as well as on SdrDiskFullError: the two bases inherit the
    # field from different classes, so the subclass says which one holds.
    suggested_action: str | None = SDR_DISK_FULL_ACTION

    def __init__(
        self,
        message: str,
        *,
        key: str | None = None,
        path: str | None = None,
        operation: str | None = None,
        required_bytes: int | None = None,
        free_bytes: int | None = None,
        limit: str | None = None,
        observed: str | None = None,
        cause: Exception | None = None,
        error_code: ErrorCode | None = None,
    ) -> None:
        StorageDiskFullError.__init__(
            self,
            message,
            key=key,
            path=path,
            operation=operation,
            required_bytes=required_bytes,
            free_bytes=free_bytes,
            limit=limit,
            observed=observed,
            cause=cause,
            error_code=error_code,
        )
        # The storage constructor takes no remediation and leaves the hosted
        # default in place; an SDR agent's operator acts on its host volume.
        self.suggested_action = SDR_DISK_FULL_ACTION


#: The AAF-* constants this module imported before FND-4299, kept importable
#: from here with a warning until v4.0.0. Literal per entry: the surface gate
#: and gen-deprecations read this table statically.
_DEPRECATED_CONSTANTS: dict[str, tuple[str, str]] = {
    "STORAGE_AUTH": (
        "the code ClassVar of a typed application_sdk.errors.AppError subclass",
        "AAF-* codes are a second error vocabulary beside code",
    ),
    "STORAGE_CONFIG": (
        "the code ClassVar of a typed application_sdk.errors.AppError subclass",
        "AAF-* codes are a second error vocabulary beside code",
    ),
    "STORAGE_DISK_FULL": (
        "the code ClassVar of a typed application_sdk.errors.AppError subclass",
        "AAF-* codes are a second error vocabulary beside code",
    ),
    "STORAGE_EMPTY_UPLOAD": (
        "the code ClassVar of a typed application_sdk.errors.AppError subclass",
        "AAF-* codes are a second error vocabulary beside code",
    ),
    "STORAGE_GATEWAY_AUTH": (
        "the code ClassVar of a typed application_sdk.errors.AppError subclass",
        "AAF-* codes are a second error vocabulary beside code",
    ),
    "STORAGE_GATEWAY_NO_ROUTE": (
        "the code ClassVar of a typed application_sdk.errors.AppError subclass",
        "AAF-* codes are a second error vocabulary beside code",
    ),
    "STORAGE_HANDOFF_INCOMPLETE": (
        "the code ClassVar of a typed application_sdk.errors.AppError subclass",
        "AAF-* codes are a second error vocabulary beside code",
    ),
    "STORAGE_INTEGRITY": (
        "the code ClassVar of a typed application_sdk.errors.AppError subclass",
        "AAF-* codes are a second error vocabulary beside code",
    ),
    "STORAGE_NOT_FOUND": (
        "the code ClassVar of a typed application_sdk.errors.AppError subclass",
        "AAF-* codes are a second error vocabulary beside code",
    ),
    "STORAGE_OPERATION": (
        "the code ClassVar of a typed application_sdk.errors.AppError subclass",
        "AAF-* codes are a second error vocabulary beside code",
    ),
    "STORAGE_PERMISSION": (
        "the code ClassVar of a typed application_sdk.errors.AppError subclass",
        "AAF-* codes are a second error vocabulary beside code",
    ),
    "STORAGE_PREFLIGHT": (
        "the code ClassVar of a typed application_sdk.errors.AppError subclass",
        "AAF-* codes are a second error vocabulary beside code",
    ),
    "STORAGE_RELOCATION": (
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
