"""Low-level obstore CRUD operations.

All functions accept an optional ``ObjectStore`` instance and a key string.
When ``store`` is omitted (or ``None``), the store is resolved from the
current :func:`~application_sdk.infrastructure.context.get_infrastructure`
context — mirroring the v2 behaviour where the store was always transparent.

By default keys are normalised via :func:`normalize_key` before being sent
to the store, which mirrors the automatic normalisation that the deprecated
``ObjectStore.as_store_key()`` performed in v2 — so staging paths like
``./local/tmp/artifacts/...`` are transparently converted to store keys like
``artifacts/...`` and leading/trailing slashes are stripped.

Pass ``normalize=False`` to bypass normalisation and use the key exactly as
supplied (useful for callers that already hold a clean store key and want to
avoid the constant import overhead, or for tests that need exact key control).

Public helpers (small payloads)
--------------------------------
* ``upload_bytes(key, data)`` — the byte-put primitive: write bytes with the
  same integrity checks and ``.sha256`` sidecar as ``upload_file``
* ``put_json(key, obj)`` — serialise to JSON and write (configs, metadata)
* ``get_bytes(key)``     — read a small object into memory, ``None`` on a
  miss; refuses anything over ``max_bytes`` (8 MiB by default)
* ``get_json(key)``      — the same read, parsed as JSON; the reader for
  ``put_json``

Internal helpers
----------------
* ``_put(key, data)``    — the raw PUT under ``put_json`` and the sidecar
  writes: no readback, no sidecar

Streaming API (large files)
----------------------------
* ``upload_file(key, local_path)``   — streaming upload with adaptive multipart
* ``download_file(key, local_path)`` — streaming download with optional hash

All calls that previously went through the implicit singleton store now
resolve from the infrastructure context automatically.  Pass ``store=my_store``
to target a specific store instead.
"""

from __future__ import annotations

import hashlib
import logging
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, ClassVar, TypeVar

import msgspec
import obstore

# obstore's typed exceptions, under the names this module has always bound
# them to. The ``obstore>=0.12`` pin guarantees both classes exist.
from obstore.exceptions import (  # noqa: F401 — importable from here in past releases
    PreconditionError as _ObstorePreconditionError,
)

if TYPE_CHECKING:
    from typing import Any

    from obstore.store import ObjectStore

    from application_sdk.infrastructure.context import InfrastructureContext

    JsonValue = dict[str, Any] | list[Any] | str | int | float | bool | None

from application_sdk import _deprecation, _env, _storage_classify
from application_sdk._install import worker_only_missing
from application_sdk._logging import get_logger

# Unused here since the streaming loops moved to ``_ops_stream`` (FND-4267),
# but importable from this module in past releases (docs/standards/symbols.md).
from application_sdk._runtime.offload import run_in_thread  # noqa: F401
from application_sdk._runtime.progress import current_progress_tracker  # noqa: F401
from application_sdk._storage_keys import (  # re-export: normalize_key's home is the obstore-free key module
    normalize_key,
)
from application_sdk.common._listing import PARTIAL_DIRNAME  # noqa: F401
from application_sdk.common.atomic import (  # noqa: F401
    disk_full_guard,
    ensure_free_space,
)

# Unused here since the gateway retry moved to ``_storage_classify``, but
# importable from this module in past releases (docs/standards/symbols.md).
from application_sdk.common.backoff import (  # noqa: F401
    Backoff,
    Jitter,
    retry_async,
)
from application_sdk.errors.leaves import NonJsonValueError

# Transfer integrity validation (FND-306). ``integrity`` holds no top-level
# storage-sibling imports — it reaches back into ``ops`` lazily — so this
# top-level import is acyclic regardless of module load order.
from application_sdk.storage import integrity
from application_sdk.storage._budget import transfer_budget  # noqa: F401

# The error mapping, the request seam, listing and the streaming loops live in
# private sibling modules (FND-4267). The names other storage modules import
# from here (``_list_items``, ``_is_not_found``, ``_drop_directory_markers``,
# ``_is_local_dir_collision``) stay importable from ``ops``.
from application_sdk.storage._ops_errors import (  # noqa: F401 — re-exported for sibling modules
    _exc_class_name,
    _is_local_dir_collision,
    _is_not_found,
    _storage_error_for,
)
from application_sdk.storage._ops_listing import (  # noqa: F401 — re-exported for sibling modules
    _confirm_head_miss,
    _drop_directory_markers,
    _list_items,
)
from application_sdk.storage._ops_seam import (
    _log_storage_event,
    _past_gateway_no_route,
)
from application_sdk.storage._ops_stream import (
    _open_download,
    _stream_upload,
    _write_download,
)
from application_sdk.storage._positional import keyword_only_after

# Back-compat re-export: the chunked/resumable download path lives in
# storage/chunked.py (BLDX-1513 follow-up split); existing
# `from application_sdk.storage.ops import download_file_chunked` callers
# keep working. chunked.py imports ops only lazily, so this is cycle-free.
from application_sdk.storage.chunked import (  # re-export
    download_file_chunked,
)

__all__ = [
    "BoundStore",
    "delete",
    "download_file",
    "download_file_chunked",
    "exists",
    "GATEWAY_INVALID_CLIENT_CODE",
    "get_bytes",
    "get_file_meta",
    "get_file_size",
    "get_json",
    "normalize_key",
    "ObjectMeta",
    "put_json",
    "upload_bytes",
    "upload_file",
]


logger = get_logger(__name__)

_T = TypeVar("_T")


@dataclass(frozen=True, slots=True)
class ObjectMeta:
    """One stored object's key, size and etag.

    What :func:`get_file_meta` and
    :func:`~application_sdk.storage.batch.list_keys_with_meta` return per
    object; :class:`~application_sdk.storage.batch.DataObject`, from
    :func:`~application_sdk.storage.batch.list_data_objects`, extends it with
    ``has_sidecar``. Read the fields by name. It serialises as a JSON object
    (msgspec, Pydantic, Temporal's data converters).
    """

    key: str
    #: Size in bytes.
    size: int
    #: ``None`` on stores that don't report one.
    etag: str | None


class _LegacyTupleAccess(ObjectMeta):
    """An :class:`ObjectMeta` that still reads like the tuple it replaced.

    ``get_file_meta`` returned ``(size, e_tag)`` and ``list_keys_with_meta``
    ``(key, size, e_tag)`` until 3.63. These subclasses keep unpacking,
    indexing, ``len()`` and comparing with such a tuple working for one
    release, each with a ``DeprecationWarning`` that names the caller's line.
    ``isinstance(result, tuple)`` is the one tuple behaviour they cannot keep.
    Remove them in v4.0.0; the functions then return plain :class:`ObjectMeta`.

    Equality and hashing follow the old tuple, so a result still finds, and
    is found by, the equal tuple in a ``dict`` or ``set``. The price: until
    v4.0.0 a result is not equal to a plain :class:`ObjectMeta` (or to another
    function's result) with the same fields, because no single hash can match
    both ``(size, etag)`` and ``ObjectMeta(key, size, etag)``. Compare fields.
    """

    __slots__ = ()

    #: The old tuple's fields, in its order.
    _LEGACY_FIELDS: ClassVar[tuple[str, ...]] = ()
    #: The call whose result this is, for the warning.
    _LEGACY_SOURCE: ClassVar[str] = ""

    def _old_tuple(self) -> tuple[str | int | None, ...]:
        """The old tuple, without a warning: for hashing, which old code never sees."""
        return tuple(getattr(self, name) for name in self._LEGACY_FIELDS)

    def _legacy_tuple(self) -> tuple[str | int | None, ...]:
        """The old tuple, after warning the caller of the dunder that wants it."""
        _deprecation.warn_deprecated(
            f"Unpacking, indexing or tuple-comparing a {self._LEGACY_SOURCE} result",
            "its fields by name ("
            + ", ".join(f"obj.{name}" for name in self._LEGACY_FIELDS)
            + ")",
            "4.0.0",
            # warn_deprecated -> _legacy_tuple -> the dunder -> the caller.
            stacklevel=3,
        )
        return self._old_tuple()

    def __iter__(self) -> Iterator[str | int | None]:
        return iter(self._legacy_tuple())

    def __getitem__(self, index: int | slice) -> object:
        return self._legacy_tuple()[index]

    def __len__(self) -> int:
        return len(self._legacy_tuple())

    def __bool__(self) -> bool:
        # Without this, truthiness falls back to __len__ and ``if meta:``
        # would warn. A tuple of two or three fields was always truthy.
        return True

    def __eq__(self, other: object) -> bool:
        if isinstance(other, tuple):
            return self._legacy_tuple() == other
        if type(other) is type(self):
            # Same function's result: every field, key included. Equal
            # results have equal old tuples, so equal hashes.
            return (self.key, self.size, self.etag) == (
                other.key,
                other.size,
                other.etag,
            )
        return NotImplemented

    def __hash__(self) -> int:
        # The old tuple's hash: equal to the hash of every tuple this
        # compares equal to (Python's dict/set contract).
        return hash(self._old_tuple())


if TYPE_CHECKING:
    # What a type checker sees: an ObjectMeta that is also the old tuple, so
    # code that unpacks or indexes a result keeps precise types (``key: str``,
    # ``size: int``) and its own pyright run stays green through the
    # deprecation. At runtime neither class is a tuple subclass.

    class _LegacyFileMeta(ObjectMeta, tuple[int, str | None]): ...

    class _LegacyListedObject(ObjectMeta, tuple[str, int, str | None]): ...

else:

    @dataclass(frozen=True, slots=True, eq=False)
    class _LegacyFileMeta(_LegacyTupleAccess):
        """:func:`get_file_meta`'s result; unpacks as ``(size, etag)``."""

        _LEGACY_FIELDS = ("size", "etag")
        _LEGACY_SOURCE = "get_file_meta()"

    @dataclass(frozen=True, slots=True, eq=False)
    class _LegacyListedObject(_LegacyTupleAccess):
        """A :func:`list_keys_with_meta` item; unpacks as ``(key, size, etag)``."""

        _LEGACY_FIELDS = ("key", "size", "etag")
        _LEGACY_SOURCE = "list_keys_with_meta() / list_data_keys_with_meta()"


class BoundStore:
    """An :class:`~obstore.store.ObjectStore` paired with per-write put attributes.

    Returned by :func:`~application_sdk.storage.binding.create_store_from_binding_with_put_attrs`
    (and similar helpers) when the Dapr binding specifies a ``storageClass`` or other
    per-write options.  Pass a ``BoundStore`` anywhere an ``ObjectStore`` is accepted:
    :func:`upload_file`, :func:`_put`, and the SDK I/O helpers automatically extract
    both the underlying store and its attributes without extra plumbing at the call site.
    """

    __slots__ = ("_put_attributes", "_store")

    def __init__(
        self,
        store: ObjectStore,
        put_attributes: dict[str, str] | None = None,
    ) -> None:
        self._store = store
        self._put_attributes = put_attributes

    @property
    def store(self) -> ObjectStore:
        """Underlying obstore instance."""
        return self._store

    @property
    def put_attributes(self) -> dict[str, str] | None:
        """Per-write put attributes (e.g. ``{"Storage-Class": "STANDARD_IA"}``)."""
        return self._put_attributes


def _safe_join_under(root: Path | str, rel: str) -> Path:
    """Join *rel* under *root* and reject path-traversal escapes.

    S3-style keys use POSIX separators, so *rel* is split with
    :class:`~pathlib.PurePosixPath` before being joined to *root*. The
    candidate path is then resolved and compared against the resolved
    *root*; anything that escapes (``..`` segments, symlinks pointing
    outside, etc.) is rejected before the caller writes to disk.

    Args:
        root: Local destination directory.
        rel: Relative path derived from an object-store key.

    Returns:
        Resolved absolute :class:`~pathlib.Path` guaranteed to be inside
        *root*.

    Raises:
        StorageError: If *rel* resolves outside *root*.
    """
    from application_sdk.storage.errors import StorageError  # noqa: PLC0415

    resolved_root = Path(root).resolve()
    parts = PurePosixPath(rel.lstrip("/")).parts
    candidate = (resolved_root / Path(*parts)).resolve() if parts else resolved_root
    if not candidate.is_relative_to(resolved_root):
        raise StorageError(f"Path traversal detected in key: {rel!r}")
    return candidate


def _normalize_listing_prefix(prefix: str, normalize: bool) -> str:
    """Return *prefix* normalised for a listing call.

    Applies :func:`normalize_key` when *normalize* is ``True``, then ensures
    the result ends with ``"/"`` so prefix matching never bleeds into sibling
    directories.
    """
    if normalize and prefix:
        prefix = normalize_key(prefix)
        if prefix and not prefix.endswith("/"):
            prefix = prefix + "/"
    return prefix


def _infrastructure() -> InfrastructureContext | None:
    """The worker's infrastructure context, or ``None`` when none is set.

    Also ``None`` on an api-only install (the API host), which ships this
    module without the worker's infrastructure: the host always passes its
    store explicitly.
    """
    try:
        from application_sdk.infrastructure.context import (  # noqa: PLC0415 — worker-only; absent on the API host
            get_infrastructure,
        )
    except ModuleNotFoundError as exc:
        if not worker_only_missing(exc):
            raise
        return None
    return get_infrastructure()


def _resolve_store(store: BoundStore | ObjectStore | None) -> ObjectStore:
    """Return the underlying ObjectStore, resolving from infrastructure when None.

    Accepts a :class:`BoundStore` (unwraps it), a raw ``ObjectStore``, or ``None``
    (resolved from the infrastructure context).

    Raises:
        ObjectStoreNotProvidedError: If *store* is ``None`` and no infrastructure context is set.
    """
    if store is not None:
        return store.store if isinstance(store, BoundStore) else store
    infra = _infrastructure()
    if infra is None or infra.storage is None:
        from application_sdk.storage.errors import (  # noqa: PLC0415 — circular: storage/__init__.py loads sibling modules
            ObjectStoreNotProvidedError,
        )

        raise ObjectStoreNotProvidedError()
    return infra.storage


def _resolve_put_attributes(
    store: BoundStore | ObjectStore | None,
) -> dict[str, str] | None:
    """Return binding-level put attributes for *store*, or ``None``.

    Resolution order:
    1. ``BoundStore`` — return its embedded ``put_attributes`` directly.
    2. ``store is None`` — return ``infra.storage_put_attributes``.
    3. ``store is infra.storage`` — same as (2); handles callers that hold an
       explicit reference to the infra deployment store.
    4. ``store is infra.upstream_storage`` — return
       ``infra.upstream_storage_put_attributes``; covers SDR-mode App.upload.
    5. Any other explicit store (CloudStore, test stores, etc.) — ``None``.

    Uses identity (``is``) rather than equality because obstore stores are unhashable.
    """
    if isinstance(store, BoundStore):
        return store.put_attributes
    infra = _infrastructure()
    if infra is None:
        return None
    if store is None or store is infra.storage:
        return infra.storage_put_attributes
    if infra.upstream_storage is not None and store is infra.upstream_storage:
        return infra.upstream_storage_put_attributes
    return None


#: The blobstorage proxy's "I could not look your signing key up in Keycloak"
#: verdict. See :class:`~application_sdk.storage.errors.
#: StorageGatewayAuthUnavailableError` for why this is a gateway-availability
#: signal rather than a credential one. Defined in the shared table.
GATEWAY_INVALID_CLIENT_CODE = _storage_classify.GATEWAY_INVALID_CLIENT_CODE


async def _finalize_upload_integrity(
    key: str,
    path: Path | None,
    store: BoundStore | ObjectStore | None,
    resolved: ObjectStore,
    *,
    declared_size: int,
    bytes_sent: int,
    digest: str | None,
    verify: bool | None,
    write_sidecar: bool | None,
) -> None:
    """Validate a completed upload, then record its digest (FND-306).

    Kept out of :func:`upload_file`'s body: the transport there (part sizing,
    the streaming loop, error translation, cleanup) and this validation
    sequence change for unrelated reasons, and the next edit to either should
    review on its own.

    The order is load-bearing. The local-truncation check comes first because
    it invalidates the object itself; the readback next; and the sidecar only
    after both pass — a sidecar must never advertise a digest for an object
    this same upload just rejected, or a downstream reader would "verify" a
    corrupt file successfully.

    Args:
        key: Normalised destination key, as written.
        path: Local source file, or ``None`` for an in-memory payload
            (:func:`upload_bytes`), which has no file to shrink under it.
        store: Caller's store argument — passed to the sidecar write so a
            ``BoundStore``'s put attributes still apply.
        resolved: Underlying store, for the readback HEAD.
        declared_size: ``st_size`` observed before the read began.
        bytes_sent: Bytes actually streamed to the store.
        digest: Streaming SHA-256, or ``None`` when hashing was off.
        verify: Per-call verification flag (``None`` → env default).
        write_sidecar: Per-call sidecar flag (``None`` → env default).

    Raises:
        StorageIntegrityError: If the local file shrank while being read.
        StorageError: If the object is absent afterwards, or is not the size
            that was sent.
    """
    if integrity.verification_enabled(verify):
        if path is not None:
            integrity.check_local_file_stable(
                key, path, declared_size=declared_size, bytes_read=bytes_sent
            )
        # Confirmed: a gateway instance without routes answers this HEAD with
        # a bodiless 404, which would fail an upload that landed.
        remote_meta = await _get_file_meta_confirmed(key, resolved, normalize=False)
        if remote_meta is None:
            # The writer reported success but the object is not there. The
            # zero-byte case is the known one (some S3-style backends drop
            # empty objects), and a size comparison would pass it — 0 sent,
            # 0 found — so absence is checked separately from length.
            from application_sdk.storage.errors import StorageError  # noqa: PLC0415

            source = path if path is not None else "memory"
            raise StorageError(
                f"Upload of '{key}' reported success but the object is absent "
                f"from the store afterwards ({bytes_sent} bytes sent from "
                f"{source}). Some S3-style backends silently drop empty objects; "
                f"others need read-your-writes consistency that this store "
                f"does not offer.",
                key=key,
            )
        integrity.check_transfer_size(
            "upload",
            key,
            expected=bytes_sent,
            actual=remote_meta.size,
            local_path=path,
        )

    if digest is not None and integrity.sidecar_writes_enabled(write_sidecar):
        await integrity.write_digest_sidecar(store, key, digest=digest)


async def _discard_sidecar_before_overwrite(
    key: str,
    store: BoundStore | ObjectStore | None,
    *,
    compute_hash: bool,
    write_sidecar: bool | None,
) -> None:
    """Remove *key*'s old digest sidecar before the object PUT, when one is recorded.

    :func:`_finalize_upload_integrity` writes the new sidecar only after the
    object, so the old one has to go first: otherwise a process killed between
    the two writes leaves the new bytes described by the old digest, and the
    next verified download fails them as corrupt. Uploads that record no
    digest (``compute_hash=False`` for external stores, or sidecar writes off)
    leave the store's sidecars alone, as they did before.
    """
    if compute_hash and integrity.sidecar_writes_enabled(write_sidecar):
        await integrity._discard_digest_sidecar(store, key)


@keyword_only_after("key")
async def upload_file(
    key: str,
    local_path: str | Path,
    store: BoundStore | ObjectStore | None = None,
    *,
    chunk_size: int | None = None,
    normalize: bool = True,
    retain_local_copy: bool = True,
    compute_hash: bool = True,
    verify: bool | None = None,
    write_sidecar: bool | None = None,
) -> str | None:
    """Stream-upload a local file to *key* in the store.

    Uses obstore's multipart writer so arbitrarily large files are uploaded
    without materialising the whole content in memory.  The part size is
    adapted automatically to stay under S3's 10,000-part limit.

    A single pass over the file simultaneously feeds each chunk to the
    SHA-256 hasher and the store writer.

    The only in-function retry is the store seam's: the blobstorage
    gateway's transient ``404 "no Route matched"`` (a gateway instance serving
    traffic before its routes synced), with jittered backoff, on the upload
    and on every request after it (readback HEAD, sidecar PUT). object_store's
    Rust retry layer never retries a 404, and Temporal's task retries can land
    back on the same gateway instance within a second or two, so the request
    retries on its own schedule. Every other failure raises on the first attempt.

    **Integrity (FND-306).** This is the single upstream convergence point for
    every upload in the SDK, so the write-side validations live here rather
    than at each call site.  After the writer closes, three things happen (all
    governed by ``ATLAN_STORAGE_VERIFY_TRANSFERS``):

    1. the local file is confirmed not to have shrunk while it was being read
       — a truncation under the reader would have put a partial artifact in the
       store (:class:`~application_sdk.storage.errors.StorageIntegrityError`);
    2. a HEAD confirms the store recorded exactly the bytes we sent — this is
       what catches the S3-style backends that silently drop an object
       (retryable ``StorageError``);
    3. the streamed SHA-256 is written to a ``{key}.sha256`` sidecar so a
       *downstream* app — a different process, on a different pod, days later
       — can detect an artifact whose producer died mid-write.

    Args:
        key: Destination object key.  Normalised by default.
        local_path: Path to the local file to upload.
        store: Target store, or ``None`` to use the infrastructure store.
        chunk_size: Desired chunk / part size in bytes, honoured only when
            ``ATLAN_STORAGE_UPLOAD_PART_SIZE_BYTES`` is unset — a deployment
            that sets it overrides the caller, since the workable part size
            depends on the destination the deployment writes to rather than on
            the app.  Defaults to 8 MiB when neither is given.  Increased
            automatically if the file is large enough to exceed the 9,900-part
            safety limit.  See the constant's docstring for the
            S3-proxy-over-GCS case that makes part *count* what matters.
        normalize: When ``True`` (default), normalise *key* before use.
        retain_local_copy: When ``True`` (default), keep the local file after
            upload.  When ``False``, delete the local file after a successful
            upload.
        compute_hash: When ``True`` (default), compute a SHA-256 digest of the
            file while streaming and return it as a hex string.  Higher-level
            SDK transfer helpers use this digest to write a ``{key}.sha256``
            integrity record alongside the uploaded object, enabling
            deduplication and corruption detection on subsequent downloads.
            Pass ``False`` for external stores (e.g. ``CloudStore``) that do
            not participate in the SDK integrity protocol.  Implies
            ``write_sidecar=False``.
        verify: Run the post-upload integrity validations described above.
            ``None`` (default) follows ``ATLAN_STORAGE_VERIFY_TRANSFERS``.
        write_sidecar: Write the ``{key}.sha256`` sidecar.  ``None`` (default)
            follows ``ATLAN_STORAGE_WRITE_SIDECARS``.  Ignored when
            *compute_hash* is ``False`` (there is no digest to record).

    Returns:
        Hex-encoded SHA-256 digest of the uploaded file if *compute_hash* is
        ``True``, else ``None``.

    Raises:
        StorageError: If the upload fails, or the object the store reports
            after the write is not the size that was sent.
        StorageIntegrityError: If the local file shrank while it was being
            read, so the uploaded object is a truncated prefix of it.
        ObjectStoreNotProvidedError: If *store* is ``None`` and no infrastructure store is set.

    Note:
        Zero-byte uploads are allowed but emit a warning — some S3-style backends
        may not persist an empty object.  GCS and local stores handle them correctly.
        With verification on, a backend that drops the object is no longer silent:
        the post-upload HEAD turns it into a ``StorageError``.
    """
    resolved = _resolve_store(store)
    put_attributes = _resolve_put_attributes(store)
    if normalize:
        key = normalize_key(key)

    path = Path(local_path)
    file_size = path.stat().st_size  # noqa: ASYNC240 — one stat for the upload size; the bytes stream through _stream_upload
    await _discard_sidecar_before_overwrite(
        key, store, compute_hash=compute_hash, write_sidecar=write_sidecar
    )
    digest, bytes_sent = await _stream_upload(
        key,
        path,
        resolved,
        put_attributes,
        file_size=file_size,
        chunk_size=chunk_size,
        compute_hash=compute_hash,
    )

    await _finalize_upload_integrity(
        key,
        path,
        store,
        resolved,
        declared_size=file_size,
        bytes_sent=bytes_sent,
        digest=digest,
        verify=verify,
        write_sidecar=write_sidecar,
    )

    if not retain_local_copy:
        resolved_path = path.resolve()  # noqa: ASYNC240 — one resolve() of the uploaded path for the staging-root containment check
        staging_root = Path(_env.temporary_path()).resolve()  # noqa: ASYNC240 — one resolve() of the staging root for the containment check
        # Only delete files within the staging directory to prevent path traversal
        if resolved_path.is_relative_to(staging_root):
            try:
                resolved_path.unlink(missing_ok=True)
            except OSError as exc:
                logger.debug(
                    "Failed to delete local file (cleanup): %s", type(exc).__name__
                )

    return digest


@keyword_only_after("key")
async def download_file(
    key: str,
    local_path: str | Path,
    store: BoundStore | ObjectStore | None = None,
    *,
    compute_hash: bool = False,
    min_chunk_size: int = 10 * 1024 * 1024,
    normalize: bool = True,
    verify: bool | None = None,
    expected_sha256: str | None = None,
    sidecar_present: bool | None = None,
) -> str | None:
    """Stream-download *key* from the store to a local file.

    Uses obstore's streaming GET so arbitrarily large files are written to
    disk without materialising the whole content in memory.

    **Integrity (FND-306).** This is the downstream convergence point for every
    small-file download in the SDK (``download_file_chunked`` delegates here
    below its chunking threshold), so the read-side validations live here.
    With verification on, the bytes written to disk are compared against the
    size the store declared for the object, and — when the producer left a
    ``{key}.sha256`` sidecar — the content is hashed and compared against it.
    A digest mismatch means the stored object is corrupt at source and raises
    a non-retryable
    :class:`~application_sdk.storage.errors.StorageIntegrityError` naming the
    key and both digests, instead of letting a truncated file reach a parser
    and surface as an unattributable ``Malformed JSON`` deep inside DuckDB.

    **Atomic publish (CONNECT-1126).** The bytes stream into a uniquely-named
    temp file inside the ``.sdk-partial`` staging directory beside the
    destination (created 0o600 by ``mkstemp``: owner-only, since downloaded
    artifacts can contain extracted customer metadata; staged there so no SDK
    tree walk can adopt it) and land at *local_path* via ``os.replace``. The
    destination therefore never holds a partial file — a concurrent reader,
    or a second download of the same shared ``local_path``, sees only the
    previous complete content or the new complete content. On Windows the
    publish additionally requires that no other handle holds the destination
    open: ``os.replace`` raises ``PermissionError`` rather than succeeding,
    so a concurrent reader turns a corrupt read into a failed write.

    Args:
        key: Source object key.  Normalised by default.
        local_path: Destination path (file will be created or overwritten).
            Parent directories are created automatically.
        store: Source store, or ``None`` to use the infrastructure store.
        compute_hash: When ``True``, compute and return the SHA-256 digest
            while streaming.  When ``False`` (default), returns ``None``.
            Verification may enable hashing internally; the digest is still
            only *returned* when this is ``True``.
        min_chunk_size: Minimum chunk size hint passed to the stream iterator
            (default 10 MiB).
        normalize: When ``True`` (default), normalise *key* before use.
        verify: Run the integrity validations described above.  ``None``
            (default) follows ``ATLAN_STORAGE_VERIFY_TRANSFERS``.
        expected_sha256: Digest to verify the content against.  Pass it when
            the caller already holds the producer's digest — the sidecar
            lookup is then skipped, saving a round trip.  ``None`` (default)
            fetches the sidecar when verification is on.
        sidecar_present: Whether ``{key}.sha256`` exists, when a prior listing
            already established it.  Saves the existence probe on prefix
            downloads, where the listing has already enumerated every sidecar.

    Returns:
        Hex-encoded SHA-256 digest if *compute_hash* is ``True``, else ``None``.

    Raises:
        StorageNotFoundError: If *key* does not exist in the store.
        StorageDiskFullError: If the local volume is out of space
            (``ENOSPC`` / ``EDQUOT``) for the object, or already has less free
            space than the store declared for it. A ``DiskFullError``
            (``RESOURCE_EXHAUSTED_DISK_FULL``) that is also a ``StorageError``.
        StorageError: If the download or write fails for any other reason, or
            fewer bytes reached disk than the store declared for the object.
        StorageIntegrityError: If the downloaded content does not match the
            digest its producer recorded.
        ObjectStoreNotProvidedError: If *store* is ``None`` and no infrastructure store is set.
    """
    resolved = _resolve_store(store)
    if normalize:
        key = normalize_key(key)

    path = Path(local_path)

    verifying = integrity.verification_enabled(verify)
    # Hash while streaming whenever verification is on: the bytes are already
    # in hand, so this costs CPU only and no re-read. The sidecar lookup that
    # decides whether the digest is *compared* runs after the transfer — doing
    # it first would let a store-wide failure surface as a sidecar error and
    # mask the real download failure (and its telemetry) behind it.
    h = hashlib.sha256() if (compute_hash or verifying) else None
    started = time.monotonic()

    result = await _open_download(resolved, key, started)

    bytes_written = await _write_download(
        result,
        path,
        key,
        local_path,
        digest=h,
        min_chunk_size=min_chunk_size,
        started=started,
    )

    elapsed_ms = (time.monotonic() - started) * 1000.0
    _log_storage_event(
        logging.DEBUG,
        "download",
        key,
        outcome="success",
        elapsed_ms=elapsed_ms,
        size_bytes=bytes_written,
    )

    digest = h.hexdigest() if h is not None else None

    # ── Integrity: validate before the caller can parse it (FND-306) ─────────
    if verifying:
        # result.meta came back with the GET — the declared length costs no
        # extra round trip. A stream that ended early is a truncated download,
        # distinct from an object that is corrupt in the store.
        integrity.check_transfer_size(
            "download",
            key,
            expected=int(result.meta["size"]),
            actual=bytes_written,
            local_path=path,
        )
        if expected_sha256 is None:
            expected_sha256 = await integrity.read_expected_digest(
                resolved, key, sidecar_present=sidecar_present
            )
        if expected_sha256 is not None and digest is not None:
            # The corrupt file is deliberately left on disk: byte-stability
            # across fresh downloads is what distinguishes "corrupt at source"
            # from "flaky transfer", and an operator cannot check that against
            # a file we deleted. A retry atomically publishes a fresh download
            # over it.
            integrity.check_transfer_digest(
                "download",
                key,
                expected=expected_sha256,
                actual=digest,
                local_path=path,
            )

    return digest if compute_hash else None


async def get_file_size(
    key: str,
    store: BoundStore | ObjectStore | None = None,
    *,
    normalize: bool = True,
) -> int | None:
    """Return the byte size of *key* via a HEAD request, or ``None`` if not found.

    Thin wrapper over :func:`get_file_meta` (same single HEAD request) that
    discards the etag. Prefer :func:`get_file_meta` when you also need the
    etag — e.g. to version-pin a subsequent chunked download.

    Args:
        key: Object key / path.  Normalised by default.
        store: An obstore-compatible store instance, or ``None`` to use the
            store from the current infrastructure context.
        normalize: When ``True`` (default), normalise *key* before use.

    Returns:
        File size in bytes, or ``None`` if the key does not exist.

    Raises:
        StorageError: For non-404 errors.
        ObjectStoreNotProvidedError: If *store* is ``None`` and no infrastructure store is set.
    """
    meta = await get_file_meta(key, store=store, normalize=normalize)
    return None if meta is None else meta.size


@keyword_only_after("key")
async def get_file_meta(
    key: str,
    store: BoundStore | ObjectStore | None = None,
    *,
    normalize: bool = True,
) -> _LegacyFileMeta | None:
    """Return the :class:`ObjectMeta` of *key*, or ``None`` if not found.

    Same single HEAD request as :func:`get_file_size`, but also surfaces the
    object's etag so callers can version-pin subsequent range GETs
    (:func:`download_file_chunked` ``etag=``) without a second HEAD.

    Raises:
        StorageError: For non-404 errors.
        ObjectStoreNotProvidedError: If *store* is ``None`` and no infrastructure store is set.
    """
    resolved = _resolve_store(store)
    if normalize:
        key = normalize_key(key)
    try:
        meta = await _past_gateway_no_route(
            "head", key, lambda: obstore.head_async(resolved, key)
        )
        return _LegacyFileMeta(key=key, size=int(meta["size"]), etag=meta.get("e_tag"))
    # conformance: ignore[E004] not-found returns None as documented API contract; other exceptions re-raised via StorageError chain
    except Exception as exc:
        if _is_not_found(exc):
            return None
        raise _storage_error_for(
            exc, key, f"Failed to head key '{key}'", resolved
        ) from exc


#: Default ``max_bytes`` of :func:`get_bytes` and :func:`get_json`. Those
#: readers hold the whole object in memory, outside the transfer memory
#: budget, so they refuse anything file-sized before reading its body.
_SMALL_OBJECT_MAX_BYTES = 8 * 1024 * 1024


async def _read_object(
    key: str,
    store: BoundStore | ObjectStore | None,
    *,
    normalize: bool,
    max_bytes: int | None,
) -> bytes | None:
    """One GET into memory: ``None`` on a miss, refusing a body over *max_bytes*.

    ``max_bytes=None`` reads any size; only the SDK's internal readers pass it.
    """
    resolved = _resolve_store(store)
    if normalize:
        key = normalize_key(key)
    try:
        result = await _past_gateway_no_route(
            "get", key, lambda: obstore.get_async(resolved, key)
        )
        # The size comes from the response headers, so an oversized object is
        # refused before its body is read: it is never held in memory.
        size = int(result.meta["size"])
        if max_bytes is None or size <= max_bytes:
            # The body is read with the async accessor: GetResult.bytes()
            # would block the event loop (and every heartbeat on it) for as
            # long as a slow store takes to send the body. Only the request
            # is retried.
            raw = await result.bytes_async()
            return bytes(raw)
    # conformance: ignore[E004] not-found returns None as documented API contract; other exceptions re-raised via StorageError chain
    except Exception as exc:
        if _is_not_found(exc):
            return None
        raise _storage_error_for(
            exc, key, f"Failed to get key '{key}'", resolved
        ) from exc
    from application_sdk.storage.errors import (  # noqa: PLC0415 — circular: storage/__init__.py loads sibling modules
        StorageObjectTooLargeError,
    )

    raise StorageObjectTooLargeError(
        f"Object '{key}' is {size} bytes, over the {max_bytes}-byte max_bytes "
        "of get_bytes/get_json, which hold the whole object in memory and are "
        "for small objects (markers, configs). Download a file with "
        "download_file(key, local_path=...), or download_file_chunked for "
        "GB-class objects. Pass a larger max_bytes only if this object must "
        "be read into memory.",
        key=key,
        size=size,
        max_bytes=max_bytes,
    )


async def get_bytes(
    key: str,
    *,
    store: BoundStore | ObjectStore | None = None,
    normalize: bool = True,
    max_bytes: int = _SMALL_OBJECT_MAX_BYTES,
) -> bytes | None:
    """Read a small object (8 MiB cap) into memory; for files use download_file.

    Returns the bytes stored at *key*, or ``None`` if the key does not exist.
    The reader for small payloads written with :func:`upload_bytes`, such as
    markers, sidecars and configs. The whole object is held in memory,
    outside the transfer memory budget, so an object over *max_bytes* is
    refused before its body is read. To move a file, use
    :func:`download_file` (or :func:`download_file_chunked` for GB-class
    objects): they stream to disk and check the ``.sha256`` sidecar, which
    this read does not.

    A miss returns ``None``, as :func:`get_file_size` and
    :func:`get_file_meta` do; every other failure raises. On S3, GCS and
    Azure a missing bucket or container answers with the same 404 as a
    missing object, so it also reads as ``None``.

    Args:
        key: Object key / path.  Normalised by default (see :func:`normalize_key`).
        store: An obstore-compatible store instance, or ``None`` to use the
            store from the current infrastructure context.
        normalize: When ``True`` (default), normalise *key* before use.
            Pass ``False`` to use *key* exactly as supplied.
        max_bytes: Largest object, in bytes, the call reads. Defaults to
            8 MiB. Raise it only for an
            object that must be in memory; a file belongs on
            :func:`download_file`.

    Returns:
        Raw bytes, or ``None`` if the key was not found.

    Raises:
        StorageObjectTooLargeError: If the object is larger than *max_bytes*;
            raised before the body is read.
        StorageError: For non-404 errors (permission denied, I/O error, etc.).
        ObjectStoreNotProvidedError: If *store* is ``None`` and no infrastructure store is set.
    """
    return await _read_object(key, store, normalize=normalize, max_bytes=max_bytes)


async def _get_bytes(
    key: str,
    store: BoundStore | ObjectStore | None = None,
    *,
    normalize: bool = True,
) -> bytes | None:
    """Fetch the bytes stored at *key*, of any size, or ``None`` if the key does not exist.

    **Internal use only**: the SDK's own small reads (sidecars, manifests,
    markers) and the tests that patch them go through this name. Unlike
    :func:`get_bytes` it has no size cap and takes *store* positionally. App
    code should call :func:`get_bytes`.

    Raises:
        StorageError: For non-404 errors (permission denied, I/O error, etc.).
        ObjectStoreNotProvidedError: If *store* is ``None`` and no infrastructure store is set.
    """
    return await _read_object(key, store, normalize=normalize, max_bytes=None)


async def get_json(
    key: str,
    *,
    store: BoundStore | ObjectStore | None = None,
    normalize: bool = True,
    max_bytes: int = _SMALL_OBJECT_MAX_BYTES,
) -> JsonValue | None:
    """Read a small JSON object (8 MiB cap) written by put_json; ``None`` on a miss.

    One GET through :func:`get_bytes`, then a JSON parse. The whole object is
    held in memory, so an object over *max_bytes* is refused before its body
    is read.

    A stored JSON ``null`` also returns ``None``. When a caller must tell a
    written ``null`` from a missing key, read with :func:`get_bytes`: a miss
    is ``None`` and a stored ``null`` is ``b"null"``.

    Args:
        key: Object key / path.  Normalised by default (see :func:`normalize_key`).
        store: An obstore-compatible store instance, or ``None`` to use the
            store from the current infrastructure context.
        normalize: When ``True`` (default), normalise *key* before use.
        max_bytes: Largest object, in bytes, the call reads. Defaults to
            8 MiB.

    Returns:
        The parsed JSON value, or ``None`` if the key was not found.

    Raises:
        msgspec.DecodeError: If the object is not valid JSON (a
            ``ValueError`` subclass).
        StorageObjectTooLargeError: If the object is larger than *max_bytes*;
            raised before the body is read.
        StorageError: For non-404 errors (permission denied, I/O error, etc.).
        ObjectStoreNotProvidedError: If *store* is ``None`` and no infrastructure store is set.
    """
    raw = await get_bytes(key, store=store, normalize=normalize, max_bytes=max_bytes)
    if raw is None:
        return None
    value: JsonValue = msgspec.json.decode(raw)
    return value


async def _get_bytes_confirmed(
    key: str,
    store: BoundStore | ObjectStore | None = None,
    *,
    normalize: bool = True,
) -> bytes | None:
    """Like :func:`_get_bytes`, but confirm a not-found with a listing.

    S3, GCS and Azure answer a missing bucket or container with the same 404
    as a missing object, which :func:`_get_bytes` reads as ``None``. Where
    reporting a store that cannot answer as "missing" would be wrong (the
    config route: a 404 tells Heracles the config does not exist, a 503 that
    the store is down), this lists under the key: the listing succeeds, empty,
    when only the object is missing, and fails when the bucket or container
    is. Only a miss pays the listing.

    Returns:
        Raw bytes, or ``None`` when the object is missing and its bucket or
        container is not.

    Raises:
        StorageError: For non-404 errors, and for a listing that fails (a
            missing bucket or container).
        ObjectStoreNotProvidedError: If *store* is ``None`` and no infrastructure store is set.
    """
    resolved = _resolve_store(store)
    if normalize:
        key = normalize_key(key)
    raw = await _get_bytes(key, resolved, normalize=False)
    if raw is not None:
        return raw
    try:
        await _past_gateway_no_route(
            "list",
            key,
            lambda: obstore.list_with_delimiter_async(resolved, prefix=key),
        )
    # conformance: ignore[E004] always re-raises as StorageError; a listing that fails is not evidence the key is absent
    except Exception as exc:
        raise _storage_error_for(
            exc,
            key,
            f"Failed to list under key '{key}' to confirm it is missing",
            resolved,
        ) from exc
    return None


async def _put(
    key: str,
    data: bytes,
    store: BoundStore | ObjectStore | None = None,
    *,
    normalize: bool = True,
) -> None:
    """Write *data* to *key* in the store (creates or overwrites).

    **Internal use only** — intended for small payloads (sidecars, metadata,
    JSON configs).  For large files use :func:`upload_file` instead.

    When *store* is omitted the store is resolved from the current
    infrastructure context (see :func:`_resolve_store`).

    Args:
        key: Object key / path.  Normalised by default (see :func:`normalize_key`).
        data: Raw bytes to write.
        store: An obstore-compatible store instance, or ``None`` to use the
            store from the current infrastructure context.
        normalize: When ``True`` (default), normalise *key* before use.
            Pass ``False`` to use *key* exactly as supplied.

    Raises:
        StorageError: If the write fails.
        ObjectStoreNotProvidedError: If *store* is ``None`` and no infrastructure store is set.
    """
    resolved = _resolve_store(store)
    put_attributes = _resolve_put_attributes(store)
    if normalize:
        key = normalize_key(key)
    try:
        await _past_gateway_no_route(
            "put",
            key,
            lambda: obstore.put_async(resolved, key, data, attributes=put_attributes),
        )
    # conformance: ignore[E004] put error handler; all exceptions re-raised via StorageConfigError or StorageError chain
    except Exception as exc:
        raise _storage_error_for(
            exc, key, f"Failed to put key '{key}'", resolved
        ) from exc


@keyword_only_after("data")
async def upload_bytes(
    key: str,
    data: bytes,
    store: BoundStore | ObjectStore | None = None,
    *,
    normalize: bool = True,
    compute_hash: bool = True,
    verify: bool | None = None,
    write_sidecar: bool | None = None,
) -> str | None:
    """Write *data* to *key* — the SDK's one byte-put primitive.

    The in-memory counterpart of :func:`upload_file`, on the same transport
    (:func:`_stream_upload`): the deployment part size, the transfer-budget
    reservation, per-part progress marks, the gateway retry and the storage
    telemetry all apply, and a small payload is still one PUT. It has the same
    write-side integrity (FND-306): a HEAD confirms the store holds exactly
    ``len(data)`` bytes, and the SHA-256 of *data* is recorded in a
    ``{key}.sha256`` sidecar. Nothing is staged on local disk.

    ``batch.upload_file_from_bytes`` (deprecated) and ``CloudStore.upload_bytes``
    both delegate here. *data* is held in memory for the whole call, so use
    :func:`upload_file` for anything already on disk or too large to buffer.

    Args:
        key: Destination object key.  Normalised by default.
        data: Bytes to write.
        store: Target store, or ``None`` to use the infrastructure store.  A
            ``BoundStore``'s put attributes apply to the write.
        normalize: When ``True`` (default), normalise *key* before use.
        compute_hash: When ``True`` (default), hash *data* and return the
            digest.  Pass ``False`` for external stores (e.g. ``CloudStore``)
            that do not take part in the sidecar protocol.  Implies
            ``write_sidecar=False``.
        verify: Run the post-write size check.  ``None`` (default) follows
            ``ATLAN_STORAGE_VERIFY_TRANSFERS``.
        write_sidecar: Write the ``{key}.sha256`` sidecar.  ``None`` (default)
            follows ``ATLAN_STORAGE_WRITE_SIDECARS``.

    Returns:
        Hex-encoded SHA-256 digest of *data* if *compute_hash* is ``True``,
        else ``None``.

    Raises:
        StorageError: If the write fails, or the object the store reports
            afterwards is absent or not ``len(data)`` bytes.
        ObjectStoreNotProvidedError: If *store* is ``None`` and no infrastructure store is set.
    """
    resolved = _resolve_store(store)
    put_attributes = _resolve_put_attributes(store)
    if normalize:
        key = normalize_key(key)
    await _discard_sidecar_before_overwrite(
        key, store, compute_hash=compute_hash, write_sidecar=write_sidecar
    )
    digest, _ = await _stream_upload(
        key,
        data,
        resolved,
        put_attributes,
        file_size=len(data),
        chunk_size=None,
        compute_hash=compute_hash,
    )
    await _finalize_upload_integrity(
        key,
        None,
        store,
        resolved,
        declared_size=len(data),
        bytes_sent=len(data),
        digest=digest,
        verify=verify,
        write_sidecar=write_sidecar,
    )
    return digest


@keyword_only_after("obj")
async def put_json(
    key: str,
    obj: JsonValue,
    store: BoundStore | ObjectStore | None = None,
    *,
    normalize: bool = True,
) -> None:
    """Serialise *obj* to JSON and write to *key*.

    Convenience wrapper around :func:`_put` for small JSON payloads such as
    workflow configs and sidecar metadata.  For large files use
    :func:`upload_file` instead.

    Args:
        key: Object key / path.  Normalised by default (see :func:`normalize_key`).
        obj: A JSON value: dict (str keys), list, str, int, finite float,
            bool or None, nested freely. A tuple is written as an array and a
            ``StrEnum``/``IntEnum`` member as its value. Anything else is
            refused rather than changed on the way through: a ``datetime`` is
            not written as a string, nor ``NaN`` as ``null``.
        store: An obstore-compatible store instance, or ``None`` to use the
            store from the current infrastructure context.
        normalize: When ``True`` (default), normalise *key* before use.

    Raises:
        NonJsonValueError: If *obj* holds a non-JSON value (``datetime``,
            ``Decimal``, ``NaN``...); raised before any write.
            The same rule the state store's ``save`` and pub/sub ``publish``
            apply.
        StorageError: If the write fails.
        ObjectStoreNotProvidedError: If *store* is ``None`` and no infrastructure store is set.
    """
    NonJsonValueError.check(obj, target=key, operation="put_json")
    await _put(key, msgspec.json.encode(obj), store, normalize=normalize)


@keyword_only_after("key")
async def delete(
    key: str,
    store: BoundStore | ObjectStore | None = None,
    *,
    normalize: bool = True,
) -> bool:
    """Delete the object at *key*.

    When *store* is omitted the store is resolved from the current
    infrastructure context (see :func:`_resolve_store`).

    Args:
        key: Object key / path.  Normalised by default (see :func:`normalize_key`).
        store: An obstore-compatible store instance, or ``None`` to use the
            store from the current infrastructure context.
        normalize: When ``True`` (default), normalise *key* before use.
            Pass ``False`` to use *key* exactly as supplied.

    Returns:
        ``True`` if deleted, ``False`` if the key did not exist.

    Raises:
        StorageError: For non-404 errors.
        ObjectStoreNotProvidedError: If *store* is ``None`` and no infrastructure store is set.
    """
    resolved = _resolve_store(store)
    if normalize:
        key = normalize_key(key)
    return await _delete_key(key, resolved)


async def _delete_key(key: str, resolved: ObjectStore) -> bool:
    """Delete *key* (already normalised) from *resolved*; :func:`delete`'s body.

    **Internal use only**: also the SDK's own sidecar cleanup before an
    overwrite (``integrity._discard_digest_sidecar``), which is bookkeeping
    of the upload rather than a caller-requested delete.

    Returns:
        ``True`` if deleted, ``False`` if the key did not exist.

    Raises:
        StorageError: For non-404 errors.
    """
    try:
        await _past_gateway_no_route(
            "delete", key, lambda: obstore.delete_async(resolved, key)
        )
        return True
    # conformance: ignore[E004] not-found returns False as documented API contract; other exceptions re-raised via StorageError chain
    except Exception as exc:
        if _is_not_found(exc):
            return False
        raise _storage_error_for(
            exc, key, f"Failed to delete key '{key}'", resolved
        ) from exc


@keyword_only_after("key")
async def exists(
    key: str,
    store: BoundStore | ObjectStore | None = None,
    *,
    normalize: bool = True,
) -> bool:
    """Return ``True`` if *key* exists in the store.

    Uses a HEAD request (metadata only) — the object content is never
    downloaded, so this is safe to call on arbitrarily large objects.

    When *store* is omitted the store is resolved from the current
    infrastructure context (see :func:`_resolve_store`).

    Args:
        key: Object key / path.  Normalised by default (see :func:`normalize_key`).
        store: An obstore-compatible store instance, or ``None`` to use the
            store from the current infrastructure context.
        normalize: When ``True`` (default), normalise *key* before use.

    Returns:
        ``True`` if the object exists, ``False`` otherwise.

    Raises:
        StorageError: For non-404 errors (permission denied, I/O error, etc.).
        ObjectStoreNotProvidedError: If *store* is ``None`` and no infrastructure store is set.
    """
    resolved = _resolve_store(store)
    if normalize:
        key = normalize_key(key)
    try:
        await _past_gateway_no_route(
            "exists", key, lambda: obstore.head_async(resolved, key)
        )
        return True
    # conformance: ignore[E004] not-found returns False as documented API contract; other exceptions re-raised via StorageError chain
    except Exception as exc:
        if _is_not_found(exc):
            return False
        raise _storage_error_for(
            exc, key, f"Failed to check existence of key '{key}'", resolved
        ) from exc


# ---------------------------------------------------------------------------
# HEAD-miss confirmation
# ---------------------------------------------------------------------------
#
# A blobstorage gateway instance whose routes have not synced answers HEAD with
# a 404 that has no body. ``_is_gateway_no_route`` recognises the transient 404
# by its body text, so on a HEAD it cannot, and obstore types the answer as
# not-found: ``exists`` / ``get_file_meta`` then report a real object absent.
# A listing is body-bearing, so its gateway errors are recognised and ride the
# seam's no-route retry. The two functions below spend one listing on a HEAD
# miss to tell the two apart.
#
# The real fix is on the platform, not here: the gateway is Kong, and a Kong
# instance answers "no Route matched" only while a load balancer sends it
# traffic before its routes have loaded. Once every load balancer in front of
# Kong gates on ``/status/ready`` (APPPLAT-375 and its per-cloud follow-ups) and
# the fleet's gateway logs show no more no-route 404s, remove these two and
# point their callers back at ``exists`` / ``get_file_meta``. They are private
# so that removal needs no deprecation cycle.


async def _get_file_meta_confirmed(
    key: str,
    store: BoundStore | ObjectStore | None = None,
    *,
    normalize: bool = True,
    listing_cache: dict[str, dict[str, tuple[int, str | None]]] | None = None,
) -> ObjectMeta | None:
    """Like :func:`get_file_meta`, but confirm a miss with a listing.

    For callers where a miss is the exception and acting on a false one is
    expensive — a non-retryable not-found error, a failed hand-off. A blobstorage
    gateway instance without routes answers HEAD with a bodiless 404 for an
    object that exists; on a HEAD miss this lists the key's parent folder (a
    body-bearing request, so the gateway's 404 there is recognised and retried)
    and answers from the listing. A hit costs the one HEAD, as before; only a
    miss pays the listing.

    Not a replacement for :func:`get_file_meta` where a miss is the normal
    answer (a dedup probe, a sidecar lookup): there it would add a listing to
    the common path.

    Remove once Kong no longer takes traffic before its routes load (see the
    section comment above); callers then go back to :func:`get_file_meta`.

    Args:
        key: Object key / path.  Normalised by default.
        store: An obstore-compatible store instance, or ``None`` to use the
            store from the current infrastructure context.
        normalize: When ``True`` (default), normalise *key* before use.
        listing_cache: Parent listings already taken, keyed by listing prefix.
            Pass the same dict across calls for sibling keys so one listing
            answers every miss under a folder — during a gateway outage that
            fails many HEADs at once, without it each one re-lists the folder.
            Only reuse it while the keys under those folders are not changing.

    Returns:
        ``(size_bytes, e_tag)``, or ``None`` when neither the HEAD nor the
        listing finds *key*.

    Raises:
        StorageError: For non-404 HEAD errors, and for a listing that fails
            (including a persistent gateway no-route, which stays retryable).
        ObjectStoreNotProvidedError: If *store* is ``None`` and no infrastructure store is set.
    """
    resolved = _resolve_store(store)
    if normalize:
        key = normalize_key(key)
    meta = await get_file_meta(key, store=resolved, normalize=False)
    if meta is not None:
        return meta
    found = await _confirm_head_miss(resolved, key, listing_cache)
    if found is None:
        return None
    size, etag = found
    return ObjectMeta(key=key, size=size, etag=etag)


async def _exists_confirmed(
    key: str,
    store: BoundStore | ObjectStore | None = None,
    *,
    normalize: bool = True,
    listing_cache: dict[str, dict[str, tuple[int, str | None]]] | None = None,
) -> bool:
    """Like :func:`exists`, but confirm a miss with a listing.

    Same contract, cost and removal condition as
    :func:`_get_file_meta_confirmed`, which this wraps.
    """
    meta = await _get_file_meta_confirmed(
        key, store, normalize=normalize, listing_cache=listing_cache
    )
    return meta is not None
