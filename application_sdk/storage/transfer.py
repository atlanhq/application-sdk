"""Lower-level upload / download implementation used by the App tasks.

These functions can also be called directly from within an existing ``@task``
when task-wrapping is not desired (edge-case opt-in).

SHA-256-based deduplication
---------------------------
Every uploaded object gets a tiny sidecar ``{key}.sha256`` stored alongside it
in the object store — written by ``ops.upload_file`` itself, so it exists for
every upload path in the SDK and not just this one (FND-306).  On subsequent
uploads (``skip_if_exists=True``) the local file hash is compared against the
sidecar; the upload is skipped when they match and the data object is
present (a sidecar alone does not prove the data landed).  The same sidecar is
what the transfer primitives verify downloads against, so a truncated artifact
is caught here rather than in a downstream parser; see ``storage.integrity``.

Cross-store deduplication (SDR deployments)
-------------------------------------------
``upload()`` accepts optional ``source_ref`` and ``source_store`` parameters
(the deployment store and its file reference).  When both are supplied the
function applies a three-step strategy per file:

1. **Cross-store SHA-256 dedup** — compare the deployment-store sidecar
   against the upstream-store sidecar; skip if they match and the upstream
   data object is present (idempotent retry, no bytes transferred).
2. **Local upload** — if ``local_path`` exists on this pod, upload directly.
3. **Deployment-store fallback** — if ``local_path`` is absent (cross-pod or
   writer-deleted), stream from the deployment store to the upstream store.

``App.upload()`` always passes ``source_store=self.context.storage`` so all
callers gain the fallback automatically on the next SDK bump.

This approach is backend-agnostic (no reliance on ETag formats) and works
identically for single files and directories.
"""

from __future__ import annotations

import contextlib
import os
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from typing_extensions import deprecated

from application_sdk._runtime.offload import run_in_thread
from application_sdk._runtime.progress import current_progress_tracker
from application_sdk._storage_keys import (
    UnsafeRelativeKeyError,
    has_unsafe_segment,
    require_non_root_key,
    require_safe_relative_key,
)
from application_sdk.contracts.types import FileReference, StorageTier
from application_sdk.contracts.types_errors import RunPrefixRequiredError
from application_sdk.errors import InternalError as _InternalError
from application_sdk.observability.logger_adaptor import get_logger
from application_sdk.storage import _settings
from application_sdk.storage._manifest import MANIFEST_SUFFIX

# The batch key listers are imported at top level, unlike the other
# storage-sibling imports in this module which are lazy: ``batch`` depends only
# on ``storage.ops`` / ``storage.integrity`` and never on ``transfer``, so
# ``transfer → batch`` is unconditionally acyclic — the import is safe
# regardless of module load order.
from application_sdk.storage.batch import DataObject, list_data_objects, list_keys
from application_sdk.storage.chunked import _discard_transfer_state
from application_sdk.storage.errors import (
    StorageEmptyUploadError,
    StorageError,
    UnsafeUploadPathError,
)

# Sidecar naming, digest computation and the read/write of ``{key}.sha256`` all
# live in ``storage.integrity``, which ``ops`` calls on every transfer. This
# module holds no copy of them: a second implementation of the digest protocol
# is how the reader and the writer drift apart.
from application_sdk.storage.integrity import read_expected_digest, sha256_file
from application_sdk.storage.ops import normalize_key

__all__ = [
    "download",
    "InternalError",
    "upload",
]


_logger = get_logger(__name__)

if TYPE_CHECKING:
    from collections.abc import Callable

    from obstore.store import ObjectStore

    from application_sdk.contracts.storage import DownloadOutput, UploadOutput


# ── Deprecated names ─────────────────────────────────────────────────────────
# This was one of this module's own imports, and so importable from it, until
# FND-3796 moved the upload loop into the persist engine and left it unused.
# A consumer audit across the atlanhq fleet found no app importing it from
# here, so rather than keep a working alias that new code could pick up, it is
# a deprecated inert subclass that keeps the name importable until v4.0.
#
# ``is_sidecar_key``, ``list_data_keys`` and ``safe_list_directory`` were
# deprecated no-ops here too, and were deleted ahead of v4.0 (FND-4693): a
# no-op answering ``False`` or ``[]`` is a plausible wrong answer, which is
# worse than the ImportError that now points a caller at the real function.


@deprecated(
    "application_sdk.storage.transfer.InternalError is deprecated, matches no "
    "error the SDK raises, and will be removed in v4.0. Use "
    "application_sdk.errors.InternalError instead."
)
class InternalError(_InternalError):
    """Deprecated inert subclass kept only so the name stays importable until v4.0.

    .. deprecated:: 3.46
        Removed in v4.0. This name was ``transfer``'s import of
        :class:`application_sdk.errors.InternalError`. The SDK raises the
        real class, never this subclass, so ``except`` on it catches nothing
        the SDK raises — use :class:`application_sdk.errors.InternalError`.
    """


async def _cross_store_sha256_match(
    source_store: ObjectStore,
    source_key: str,
    target_store: ObjectStore,
    target_key: str,
) -> str | None:
    """Return the digest both stores' SHA-256 sidecars agree on, else ``None``.

    Used as step 1 of the three-step upload strategy to avoid transferring bytes
    that are already current in the target store (idempotent retry support).
    Returns ``None`` when either sidecar is absent so the upload proceeds.
    """
    source_digest = await read_expected_digest(source_store, source_key)
    if source_digest is None:
        return None
    target_digest = await read_expected_digest(target_store, target_key)
    return source_digest if source_digest == target_digest else None


async def _upload_from_store(
    source_store: ObjectStore,
    source_key: str,
    target_store: ObjectStore,
    target_key: str,
    *,
    source_listed: bool = False,
) -> tuple[bool, str, str | None]:
    """Upload a single file from *source_store* to *target_store*.

    Implements steps 1 and 3 of the three-step upload strategy:

    * Step 0 — same-object guard: when *source_store* and *target_store* are the
      same store and the keys are identical, the object already is its own
      destination — **provided it is there**.  Presence is taken from
      *source_listed*, or established with one HEAD when the key came from a
      caller-supplied ``FileReference``; only then does this return immediately,
      without even the two sidecar GETs the SHA-256 dedup would cost.  An absent
      object falls through to the copy path below and raises
      ``StorageNotFoundError`` like any other leg would.  This is the
      key-preserving deployment→deployment leg of the ADR-0014 dual write
      (FND-536).
    * Step 1 — cross-store SHA-256 dedup: skips the transfer when both stores
      already hold the same content at their respective keys: the sidecars
      agree and the target's data object is present, since a sidecar can
      outlive its data.
    * Step 3 — deployment-store fallback: downloads to a temporary local file
      and re-uploads to the target.  Both legs validate: the download against
      the source's sidecar, the upload against what the target reports back,
      and ``upload_file`` writes the target's own sidecar (FND-306).

    Args:
        source_store: Store to read *source_key* from.
        source_key: Key to copy.
        target_store: Store to write *target_key* to.
        target_key: Destination key.
        source_listed: ``True`` when the caller obtained *source_key* by listing
            *source_store*, which proves the object is there.  Lets the
            same-object guard skip its existence HEAD; leave ``False`` whenever
            the key came from a caller-supplied ``FileReference``.

    Returns ``(transferred, reason, sha256)``. *sha256* is the object's digest
    — what the directory engine's manifest records — or ``None`` for the
    same-object skip, which deliberately reads no sidecar.
    """
    from application_sdk.storage.ops import (  # noqa: PLC0415 — circular: storage/__init__.py loads sibling modules
        download_file_chunked,
        exists,
        upload_file,
    )

    if source_store is target_store and source_key == target_key:
        # Copying an object onto itself: no bytes to move and no sidecar to
        # compare. But "satisfied" must mean the object is actually there — a
        # stale FileReference pinned to a key that was never written would
        # otherwise buy a durable-looking success out of nothing. When the key
        # came from a listing that is already proven; otherwise one HEAD settles
        # it, and an absent object falls through to the copy path below, which
        # fails with the same not-found error any other leg would raise.
        if source_listed or await exists(
            source_key, store=source_store, normalize=False
        ):
            # Still progress for the heartbeat — one key resolved.
            current_progress_tracker().mark_progress("storage.copy_file")
            return False, "skipped:same_object", None

    matched = await _cross_store_sha256_match(
        source_store, source_key, target_store, target_key
    )
    if matched is not None and await exists(
        target_key, store=target_store, normalize=False
    ):
        # Two sidecar GETs and a HEAD per key: a fallback reconcile over a large
        # prefix that skips everything is still forward progress.
        current_progress_tracker().mark_progress("storage.copy_file")
        return False, "skipped:hash_match", matched

    # Staged under TEMPORARY_PATH, not the system temp dir: /tmp sits on the
    # node's root disk, far smaller than the work volume, and one large object
    # copied between stores fills it.
    from application_sdk.constants import TEMPORARY_PATH  # noqa: PLC0415

    staging_dir = Path(TEMPORARY_PATH)
    staging_dir.mkdir(parents=True, exist_ok=True)  # noqa: ASYNC240 — one mkdir of the local staging dir before an async cross-store copy
    fd, tmp_path_str = tempfile.mkstemp(dir=staging_dir)
    os.close(fd)
    tmp = Path(tmp_path_str)
    try:
        # Chunk large source objects (bounded range GETs) so a big deployment-store
        # file survives slow egress on the cross-store copy path. (BLDX-1513)
        # resume=False: mkstemp yields a fresh name per call, so a checkpoint
        # sidecar could never be reused — without this, a failed copy strands
        # a checkpoint in the staging directory until pod restart.
        await download_file_chunked(
            source_key,
            local_path=tmp,
            store=source_store,
            normalize=False,
            resume=False,
        )
        sha256 = await upload_file(
            target_key, local_path=tmp, store=target_store, normalize=False
        )
        current_progress_tracker().mark_progress("storage.copy_file")
        return True, "uploaded", sha256
    finally:
        # Suppressed for the same reason _discard_transfer_state below is: this
        # `finally` runs after a copy that may have already succeeded, so an
        # undeletable temp must not turn `(True, "uploaded")` into an OSError.
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)  # noqa: ASYNC240 — one unlink of the staging temp in a finally; an await here would be skipped on cancellation
        # Belt-and-braces: never strand either staging file for a temp
        # destination. `_discard_transfer_state` is the writer's own cleanup —
        # what it runs on a 412/404 — so this site cannot drift from the
        # staging layout the way spelling out the two deletions here would
        # (CONNECT-1126). It deliberately leaves the destination alone, hence
        # the separate unlink of `tmp` above. The part file is the half that
        # can actually survive `resume=False`: a publish failure leaves it on
        # disk as a valid resume state, and with a fresh mkstemp name no later
        # attempt will ever claim it.
        _discard_transfer_state(tmp)


async def _download_one(
    store: ObjectStore,
    store_key: str,
    local_file: Path,
    *,
    skip_if_exists: bool,
    file_size: int | None = None,
    etag: str | None = None,
    resume: bool | None = None,
    sidecar_present: bool | None = None,
) -> tuple[bool, str]:
    """Download a single file.  Returns ``(transferred, reason)``.

    *file_size* / *etag* (when known from a prior listing) are threaded to the
    chunked path so large objects fetch via bounded, version-pinned range GETs
    without a per-file HEAD; ``None`` lets the chunked path HEAD once
    (single-file case). Pass ``resume=False`` when *local_file* is a
    fresh-named temp file — its checkpoint sidecar could never be reused, so
    it would only be stranded on failure. (BLDX-1513 / BLDX-1523)

    *sidecar_present* is threaded the same way: a prefix download's listing
    already knows whether ``{key}.sha256`` exists, so the integrity check below
    the call does not have to probe for it per file (FND-306).
    """
    from application_sdk.storage.ops import (  # noqa: PLC0415 — circular: storage/__init__.py loads sibling modules
        download_file_chunked,
    )

    remote_digest: str | None = None
    if skip_if_exists and local_file.exists():  # noqa: ASYNC240 — one exists() on the local file to decide whether to compare digests
        remote_digest = await read_expected_digest(
            store, store_key, sidecar_present=sidecar_present
        )
        if remote_digest is not None:
            local_digest = await sha256_file(local_file)
            if local_digest == remote_digest:
                # See _upload_one: a hash-match skip is one file resolved, and
                # the prefix download loop below runs these sequentially.
                current_progress_tracker().mark_progress("storage.download_file")
                return False, "skipped:hash_match"

    local_file.parent.mkdir(parents=True, exist_ok=True)
    await download_file_chunked(
        store_key,
        local_path=local_file,
        store=store,
        normalize=False,
        file_size=file_size,
        etag=etag,
        resume=resume,
        # Already fetched above when skip_if_exists forced a comparison —
        # hand it down so the transfer is verified without re-reading it.
        expected_sha256=remote_digest,
        sidecar_present=sidecar_present,
    )
    current_progress_tracker().mark_progress("storage.download_file")
    return True, "downloaded"


def _derive_target_key(
    storage_path: str | None,
    _app_prefix: str,
    storage_subdir: str | None,
    leaf_name: str,
    normalize_key_fn: Callable[[str], str],
    *,
    append_leaf: bool = True,
) -> str:
    """Compute the target object-store key or prefix from call-site context.

    All four upload branches share the same key-derivation logic — this
    helper is the single source of truth so future changes (e.g. a new
    tier or namespace segment) only require one edit.

    Args:
        storage_path: Explicit destination key/prefix — returned normalised
            when non-empty. ``None`` and ``""`` both mean unset.
        _app_prefix: Run-scoped prefix injected by ``App.upload()``.
        storage_subdir: Optional subdirectory segment appended after *_app_prefix*.
        leaf_name: Filename for single-file uploads; directory basename when
            there is no *_app_prefix* (the ``else`` fallback).  Pass ``""``
            for directory-prefix derivation when *_app_prefix* is known to be
            set (``append_leaf=False`` then makes the leaf a no-op).
        normalize_key_fn: ``normalize_key`` from ``storage.ops`` (injected to
            avoid a repeated lazy import at every call site).
        append_leaf: When ``True`` (file mode), *leaf_name* is appended after
            the base.  When ``False`` (dir-prefix mode), *leaf_name* is only
            used as the fallback when neither *storage_path* nor *_app_prefix*
            is available.
    """
    # A falsy storage_path is unset, as on download and persist: "" used to
    # normalise to the bucket root. transfer.upload refuses a set value that
    # names the root ("/", the staging root) before any branch derives a key.
    if storage_path:
        return normalize_key_fn(storage_path)
    if _app_prefix:
        base = (
            f"{_app_prefix}/{normalize_key_fn(storage_subdir)}"
            if storage_subdir
            else _app_prefix
        )
        return f"{base}/{leaf_name}" if (append_leaf and leaf_name) else base
    # No explicit prefix: fall back to leaf_name only (local branches) or ""
    # (fallback branches — callers must guard against the empty result).
    return leaf_name


def _refuse_root_storage_path(storage_path: str | None) -> None:
    """Refuse a set *storage_path* that names the store root.

    ``"/"`` and the staging root normalise to ``""``, the bucket root: a write
    there lands outside every run-scoped listing and cleanup. ``None`` and
    ``""`` are unset (see :func:`_derive_target_key`) and pass.

    Raises:
        StorageRootKeyError: *storage_path* is non-empty but names the root.
    """
    if storage_path:
        require_non_root_key(storage_path, field="storage_path")


def _make_upload_output(
    local_path: str | None,
    storage_key: str,
    file_count: int,
    tier: StorageTier,
    transferred_count: int,
    reason: str,
    *,
    is_dir: bool = False,
    manifest_path: str | None = None,
) -> UploadOutput:
    """Build an ``UploadOutput`` from the common fields shared across all branches.

    All four upload branches construct identical ``FileReference`` + ``UploadOutput``
    objects — this helper eliminates the duplication and ensures ``is_durable=True``
    is always set.

    Args:
        local_path: Local path stored on the ``FileReference`` (may be ``None``
            for fallback refs whose file was never materialised on this pod).
        storage_key: Object-store key (file) or prefix (directory).  For
            directories, a trailing ``/`` is appended automatically when
            *is_dir* is ``True``.
        file_count: Number of files covered by the reference.
        tier: Storage lifecycle tier forwarded to ``FileReference``.
        transferred_count: Number of files actually transferred (0 = all
            skipped via SHA-256 match).
        reason: Human-readable transfer outcome (e.g. ``"uploaded"``).
        is_dir: When ``True``, ensures ``storage_key`` ends with ``"/"`` as
            the canonical object-store prefix convention.
        manifest_path: The directory manifest the engine wrote, if any.
    """
    from application_sdk.contracts.storage import (  # noqa: PLC0415 — circular: storage modules are imported transitively across the SDK
        UploadOutput,
    )

    store_path = (storage_key.rstrip("/") + "/") if is_dir else storage_key
    ref = FileReference(
        local_path=local_path,
        storage_path=store_path,
        is_durable=True,
        file_count=file_count,
        tier=tier,
        manifest_path=manifest_path,
    )
    return UploadOutput(ref=ref, synced=transferred_count > 0, reason=reason)


def _manifest_path(tier: StorageTier, output_path: str) -> str | None:
    """Where a directory upload's manifest goes: the tier's ``file_refs`` namespace.

    The same place persist puts its own (``_make_storage_path``), so cleanup
    and the gateway's path policy treat both alike. ``App.upload()``'s
    default prefix is the run root, which contains that namespace: the
    manifest then sits inside the data prefix, in the SDK-owned
    ``file_refs/`` subtree that already holds persisted refs and their
    manifests (see ``docs/standards/cross-repo-contracts.md``).

    ``None`` — no manifest, the ref lists as before — when the tier needs a
    run prefix and the caller supplied none (a direct ``transfer.upload``).
    """
    from application_sdk.storage.reference import (  # noqa: PLC0415 — circular: reference imports storage siblings that import this module
        _make_storage_path,
    )

    try:
        return _make_storage_path(
            FileReference(tier=tier), output_path=output_path, suffix=MANIFEST_SUFFIX
        )
    except RunPrefixRequiredError:
        return None


_FALLBACK_PREFIX_REQUIRED = (
    "upload fallback: _app_prefix or storage_path is required when using the "
    "deployment-store fallback. App.upload() always sets _app_prefix; if calling "
    "transfer.upload() directly, supply _app_prefix or storage_path."
)


async def _list_source_objects(
    source_storage_path: str, source_store: ObjectStore
) -> tuple[str, list[DataObject]]:
    """List the data objects under an SDR source-store directory.

    Shared by the partial-local reconcile branch and the local-absent
    deployment-store fallback in :func:`upload`, so the ``..`` path-traversal
    guard and the source-listing sequence stay identical between them (a future
    change to path validation can't drift between the two).

    Returns the normalised ``source_dir_prefix`` (trailing slash) and the data
    objects beneath it, sidecar (``.sha256``) keys excluded. Each carries its
    size, which the upload's manifest records for a copied object.

    Raises:
        UnsafeUploadPathError: If the normalised source path has a ``.`` or
            ``..`` segment or a NUL.
    """
    source_norm = normalize_key(source_storage_path)
    if has_unsafe_segment(source_norm) or "\x00" in source_storage_path:
        raise UnsafeUploadPathError(unsafe_path=source_storage_path)
    source_dir_prefix = source_norm.rstrip("/") + "/"
    objects = await list_data_objects(
        source_dir_prefix, store=source_store, normalize=False
    )
    return source_dir_prefix, objects


def _validated_storage_subdir(storage_subdir: str) -> str:
    """Return *storage_subdir* without its outer slashes, or refuse it.

    Validates ``normalize_key`` of the result, which is the key
    :func:`_derive_target_key` builds from it. Returns the un-normalised
    value: normalising it here as well would strip a staging prefix twice.

    Raises:
        UnsafeUploadPathError: Empty once normalised, or a dot segment or NUL.
    """
    cleaned = storage_subdir.strip("/")
    try:
        require_safe_relative_key(cleaned, field="storage_subdir")
    except UnsafeRelativeKeyError:
        raise UnsafeUploadPathError(unsafe_path=storage_subdir) from None
    return cleaned


async def upload(
    local_path: str,
    storage_path: str | None = None,
    *,
    storage_subdir: str | None = None,
    skip_if_exists: bool = False,
    raise_on_empty: bool = False,
    store: ObjectStore | None = None,
    _source_ref: FileReference | None = None,
    _source_store: ObjectStore | None = None,
    _app_prefix: str = "",
    _tier: StorageTier = StorageTier.RETAINED,
    _output_path: str = "",
    max_concurrency: int | None = None,
) -> UploadOutput:
    """Upload a local file or directory to the object store.

    When *storage_path* is ``None`` and *_app_prefix* is provided the key /
    prefix is auto-namespaced as ``{_app_prefix}/{filename}`` (files) or
    ``{_app_prefix}/`` (directories).

    When *storage_subdir* is set and *storage_path* is ``None``, the subdir name is
    appended to _app_prefix so files land at ``{_app_prefix}/{storage_subdir}/...``.
    This preserves the directory name in the object store path.

    The bytes move through the same engine as ``persist_file_reference``
    (``_persist_file`` / ``_persist_directory``): each local file gets a local
    ``{file}.sha256`` marker beside it, and a directory upload writes a
    manifest of its exact files last and returns it as ``manifest_path``. A
    task that receives the returned ref on the same worker reuses the files
    instead of downloading them back, and never reads a stray object under the
    prefix as part of the hand-off (FND-3796). Only the routing below is
    upload's own.

    Two-step upload strategy (when *_source_ref* and *_source_store* are supplied):

    1. **Local upload** — if *local_path* exists on this pod, upload directly.
       The engine handles per-file SHA-256 dedup when *skip_if_exists* is set.
    2. **Deployment-store fallback** — if *local_path* is absent (cross-pod
       KEDA-scaled SDR worker or writer-deleted by ``use_consolidation=True``),
       stream from *_source_store* to the target.  ``_upload_from_store`` performs
       a cross-store SHA-256 sidecar check before transferring bytes so a second
       call for the same file short-circuits (idempotent replay support).
    3. **Partial-local reconcile** — if *local_path* is a directory that exists
       but holds only a subset of the tree (e.g. transform activities scheduled
       across pods), upload the local files AND stream any file present in
       *_source_store* but missing locally, so the target copy is complete
       regardless of pod placement.  This fires one ``list_keys`` LIST against
       the source store per SDR directory upload — including when the local
       copy is already complete — since partial-ness cannot be detected without
       listing.  The LIST is bounded and off the per-file transfer path.

    ``App.upload()`` automatically derives *_source_ref* from *local_path* and
    always passes ``_source_store=self.context.storage``, so all existing call
    sites gain the fallback for free without API changes.

    **Step-2 prerequisite:** the file must have been produced by a ``@task`` that
    returned a ``FileReference`` — the SDK interceptor auto-uploads every returned
    ``FileReference`` to the deployment store on task completion.  Files written
    directly to the local filesystem inside a ``@task`` *without* flowing through
    a ``FileReference`` return are NOT replicated to the deployment store; step 2
    will fail with ``StorageError`` in that case.

    Args:
        local_path: Local file or directory to upload.
        storage_path: Destination key or prefix override.  Takes priority
            over *storage_subdir* and *_app_prefix* when non-empty; ``""``
            is unset, like ``None``.
        storage_subdir: Subdirectory name appended to the auto-generated run prefix.
            Ignored when *storage_path* is set.
        skip_if_exists: Skip files whose local SHA-256 matches the stored sidecar
            and whose data object is present in the store.
        raise_on_empty: When ``True``, raise ``StorageEmptyUploadError`` if
            *local_path* is a directory that contains zero files. Opt-in
            fail-loud for connectors where empty output indicates a bug
            (see BLDX-1255). Applies to the local-directory branch only.
        store: Target object store (upstream in SDR, deployment otherwise), or
            ``None`` to resolve from infrastructure.
        _source_ref: Internal — pre-computed ``FileReference`` carrying both
            ``local_path`` and ``storage_path`` for the deployment store.
            Derived and supplied exclusively by ``App.upload()``.
        _source_store: Internal — deployment-store binding used as the step-2
            fallback source.  Always ``self.context.storage`` when called via
            ``App.upload()``.
        _app_prefix: Internal prefix injected by the ``App.upload`` task.
        _output_path: Internal — the run prefix, which places a directory
            upload's manifest under the tier's ``file_refs`` namespace, as
            persist places its own. Without it a ``RETAINED`` directory upload
            writes no manifest, and its ref lists the prefix as before.
        max_concurrency: Maximum parallel uploads for directory mode.
            ``None`` (default) reads ``ATLAN_MAX_CONCURRENT_STORAGE_TRANSFERS``
            at call time.

    Returns:
        :class:`~application_sdk.contracts.storage.UploadOutput`

    Raises:
        StorageError: If *local_path* does not exist or is neither a file
            nor a directory, and no *_source_ref* / *_source_store* fallback
            is available.
        StorageEmptyUploadError: When *raise_on_empty* is ``True`` and
            *local_path* is a directory containing zero files
            (category=DATA_INTEGRITY, audience=APP_OWNER, retryable=False).
        StorageRootKeyError: *storage_path* is set but names the store root
            (``"/"``, ``"./local/tmp"``), or a local upload derives no key at
            all; either would write at the bucket root.
    """
    if max_concurrency is None:
        max_concurrency = _settings.max_concurrent_storage_transfers()
    from application_sdk.storage.ops import (  # noqa: PLC0415 — circular: storage/__init__.py loads sibling modules
        _resolve_store,
        normalize_key,
    )
    from application_sdk.storage.reference import (  # noqa: PLC0415 — circular: reference imports storage siblings that import this module
        _Dedup,
        _list_upload_files,
        _persist_directory,
        _persist_file,
        _StoreCopy,
        _validate_upload_path,
    )

    # Before any store is resolved.
    _refuse_root_storage_path(storage_path)

    resolved = _resolve_store(store)
    source_resolved = (
        _resolve_store(_source_store) if _source_store is not None else None
    )
    src = Path(local_path)
    dedup = _Dedup.REMOTE_DIGEST if skip_if_exists else _Dedup.NEVER

    # Block sensitive local paths — the engine's guard, which persist applies
    # too. Checked here, before routing, so it also refuses an absent local
    # path whose upload would take the deployment-store fallback.
    # Guard: only validate when local_path is non-empty — Path("") resolves to
    # CWD on Python/macOS, so is_dir() returns True and would upload the tree.
    #
    # Note: ATLAN_UPLOAD_FILE_BLOCKED_PATHS substring matching applies to
    # local_path only.  When the caller passes only a ref (local_path="") the
    # source is already an object-store key in the deployment store, not a local
    # filesystem path, so the env-var blocklist has no meaningful scope there.
    # The ".." path-traversal check on _source_ref.storage_path (below) covers
    # the key-injection threat for that code path.
    if local_path:
        _validate_upload_path(src)

    if storage_subdir:
        storage_subdir = _validated_storage_subdir(storage_subdir)

    if local_path and src.is_file():  # noqa: ASYNC240 — one is_file() stat to pick the single-file branch
        # ── Single file (local exists) ────────────────────────────────────
        key = _derive_target_key(
            storage_path, _app_prefix, storage_subdir, src.name, normalize_key
        )
        _, transferred = await _persist_file(resolved, src, key, dedup=dedup)
        reason = "uploaded" if transferred else "skipped:hash_match"
        return _make_upload_output(str(src), key, 1, _tier, int(transferred), reason)

    elif local_path and src.is_dir():  # noqa: ASYNC240 — one is_dir() stat to pick the directory branch
        # ── Directory (local exists) ──────────────────────────────────────
        # A locally-present directory may be *incomplete* (BLDX-1554): when the
        # parallel transform activities that populated this tree were scheduled
        # across multiple worker pods, only the subset produced on *this* pod is
        # on local disk. Uploading just the local files would silently drop whole
        # entity types from the target — the failure mode that produced orphaned
        # child entities downstream.
        #
        # To keep the target copy complete regardless of pod placement, reconcile
        # against the source (deployment) store: upload every local file AND
        # stream any file that exists in the source store but is missing locally.
        # This extends the local-absent fallback (below) — which the docstring
        # already promises for "cross-pod KEDA-scaled SDR workers" — to the
        # partially-present case. Reconciliation runs only when a *distinct*
        # source store is supplied (i.e. an SDR hand-off where upstream !=
        # deployment); in non-SDR uploads ``_source_store`` is ``None`` / the
        # same store, so local disk stays authoritative and behaviour is
        # unchanged.
        # A nameless source (".") with no prefix still derives the root.
        prefix = require_non_root_key(
            _derive_target_key(
                storage_path,
                _app_prefix,
                storage_subdir,
                src.name,
                normalize_key,
                append_leaf=False,
            ),
            field="storage_path",
        )
        # run_in_thread keeps the blocking fsync + scandir off the event loop,
        # using the dedicated pool rather than asyncio's default executor.
        files = await run_in_thread(_list_upload_files, src)
        local_rels = {str(fp.relative_to(src)).replace(os.sep, "/") for fp in files}

        # Files present in the source store but absent from this pod's copy.
        copies: list[_StoreCopy] = []
        if (
            source_resolved is not None
            and source_resolved is not resolved
            and _source_ref is not None
            and _source_ref.storage_path
        ):
            source_dir_prefix, source_objects = await _list_source_objects(
                _source_ref.storage_path, source_resolved
            )
            for obj in source_objects:
                rel = obj.key.removeprefix(source_dir_prefix)
                if rel in local_rels:
                    continue  # present locally — uploaded from local disk
                copies.append(_StoreCopy(source_resolved, obj, rel))

        if raise_on_empty and not files and not copies:
            raise StorageEmptyUploadError(
                f"upload(local_path={local_path!r}): directory contains "
                "zero files. Either the extract step produced no output, "
                "or files were written to a different path than the one "
                "passed here. If quiet-day empty uploads are expected "
                "(e.g. incremental extracts with no new data), drop "
                "``raise_on_empty=True``. Otherwise verify the extract "
                "wrote files to the expected ``local_path``. See the "
                "dbt / databricks / coalesce connectors for the "
                "stream-uploaded-per-file workaround pattern.",
                local_path=local_path,
            )

        persisted = await _persist_directory(
            resolved,
            src,
            files,
            prefix,
            dedup=dedup,
            manifest_path=_manifest_path(_tier, _output_path),
            copies=copies,
            max_concurrency=max_concurrency,
        )
        if copies:
            _logger.info(
                "upload dir reconciled against source store: %d local + %d "
                "streamed from source (prefix=%s)",
                len(files),
                len(copies),
                prefix,
            )
        return _make_upload_output(
            str(src),
            prefix,
            persisted.file_count,
            _tier,
            persisted.transferred,
            "uploaded" if persisted.transferred else "skipped:hash_match",
            is_dir=True,
            manifest_path=persisted.manifest_path,
        )

    elif (
        _source_ref is not None
        and _source_ref.storage_path
        and source_resolved is not None
    ):
        # ── Deployment-store fallback (local path absent) ──────────────────
        source_dir_prefix, source_objects = await _list_source_objects(
            _source_ref.storage_path, source_resolved
        )
        # Normalised source key for the single-file fallback below;
        # _list_source_objects returns the directory prefix (trailing slash).
        source_norm = source_dir_prefix.rstrip("/")

        if source_objects:
            # ── Directory fallback ─────────────────────────────────────────
            fallback_prefix = _derive_target_key(
                storage_path,
                _app_prefix,
                storage_subdir,
                "",
                normalize_key,
                append_leaf=False,
            )
            if not fallback_prefix:
                raise StorageError(_FALLBACK_PREFIX_REQUIRED)
            persisted = await _persist_directory(
                resolved,
                None,
                [],
                fallback_prefix,
                dedup=dedup,
                manifest_path=_manifest_path(_tier, _output_path),
                copies=[
                    _StoreCopy(
                        source_resolved, obj, obj.key.removeprefix(source_dir_prefix)
                    )
                    for obj in source_objects
                ],
                max_concurrency=max_concurrency,
            )
            return _make_upload_output(
                _source_ref.local_path,
                fallback_prefix,
                persisted.file_count,
                _tier,
                persisted.transferred,
                "uploaded" if persisted.transferred else "skipped:hash_match",
                is_dir=True,
                manifest_path=persisted.manifest_path,
            )

        else:
            # ── Single file fallback ───────────────────────────────────────
            leaf = (
                Path(_source_ref.local_path).name
                if _source_ref.local_path
                else source_norm.rsplit("/", 1)[-1]
            )
            fallback_key = _derive_target_key(
                storage_path, _app_prefix, storage_subdir, leaf, normalize_key
            )
            if not fallback_key:
                raise StorageError(_FALLBACK_PREFIX_REQUIRED)
            transferred, reason, _ = await _upload_from_store(
                source_resolved, source_norm, resolved, fallback_key
            )
            return _make_upload_output(
                _source_ref.local_path, fallback_key, 1, _tier, int(transferred), reason
            )

    else:
        raise StorageError(
            f"local_path does not exist or is not a file/directory: {local_path}"
        )


async def download(
    storage_path: str,
    local_path: str | None = None,
    *,
    skip_if_exists: bool = False,
    store: ObjectStore | None = None,
    tier: StorageTier = StorageTier.RETAINED,
) -> DownloadOutput:
    """Download a key or prefix from the object store to a local path.

    When *storage_path* ends with ``/`` (or matches multiple keys) the
    download is treated as a prefix/directory operation.  Otherwise it is
    treated as a single-file download.

    The bytes move through the same engine as ``materialize_file_reference``
    — path containment, chunked range GETs, digest verification, the per-path
    lock — and each downloaded file gets a local ``{file}.sha256`` marker
    beside it. That marker is what lets a task that receives the returned ref
    on the same worker reuse the files instead of downloading them again;
    upload ignores it.

    Args:
        storage_path: Store key (single file) or prefix (directory) to fetch.
        local_path: Local destination.  Defaults to a fresh temp file/directory
            under the run's scratch directory
            (``{TEMPORARY_PATH}/{build_output_path()}``, removed by
            ``cleanup_files``), or ``{TEMPORARY_PATH}/file-refs`` outside an
            activity.
        skip_if_exists: Skip files whose local SHA-256 matches the stored sidecar.
        store: Object store to use, or ``None`` to resolve from infrastructure.
        tier: Tier of the returned ref. ``RETAINED`` by default, so a ref a
            task returns is never deleted by ``App.cleanup_storage``: the
            caller reads bytes it does not own (FND-3815).

    Returns:
        :class:`~application_sdk.contracts.storage.DownloadOutput`

    Raises:
        StorageRootKeyError: *storage_path* is empty or names the store root
            (``"/"``, ``"./local/tmp"``); as a prefix that is the whole bucket.
    """
    from application_sdk.contracts.storage import (  # noqa: PLC0415 — circular: storage modules are imported transitively across the SDK
        DownloadOutput,
    )
    from application_sdk.storage.ops import (  # noqa: PLC0415 — circular: storage/__init__.py loads sibling modules
        _resolve_store,
    )
    from application_sdk.storage.reference import (  # noqa: PLC0415 — circular: reference imports storage siblings that import this module
        _default_materialize_dir,
        _materialize_directory,
        _materialize_guard,
        _materialize_single_file,
        _Reuse,
    )

    # "", "/" and the staging root all normalise to "", which as a prefix
    # lists every object in the bucket: refuse it before resolving a store.
    norm_path = require_non_root_key(storage_path, field="storage_path")
    resolved = _resolve_store(store)
    # The bytes move through the same engine the interceptor materialises
    # with, so what this leaves on disk — files plus their local ``.sha256``
    # sidecars — is what a later materialise of the returned ref recognises
    # and reuses instead of downloading a second time (FND-3795). Only the
    # routing below is download's own.
    reuse = _Reuse.REMOTE_DIGEST if skip_if_exists else _Reuse.NEVER

    # Determine if this is a single-key or prefix download.
    # Heuristic: if the caller passed a trailing "/", or if listing with the
    # exact key returns 0 results but listing as prefix returns >0, treat as
    # directory.  We check the trailing slash first (explicit intent).
    is_prefix = storage_path.endswith("/") or norm_path.endswith("/")

    if not is_prefix:
        # Try listing as exact key to confirm it's a single object.
        single_keys = await list_keys(norm_path + "/", store=resolved, normalize=False)
        # If there are keys under this as a prefix it's actually a directory.
        if single_keys:
            is_prefix = True

    if not is_prefix:
        # ── Single file ────────────────────────────────────────────────────
        # With no local_path the engine picks a fresh temp name, and removes
        # it (and any transfer staging) if the download fails (BLDX-1155 #5).
        ref = FileReference(
            storage_path=norm_path, is_durable=True, local_path=local_path, tier=tier
        )
        if local_path is None:
            out, downloaded = await _materialize_single_file(
                resolved, ref, None, reuse=reuse
            )
        else:
            async with _materialize_guard(local_path):
                out, downloaded = await _materialize_single_file(
                    resolved, ref, None, reuse=reuse
                )
        current_progress_tracker().mark_progress("storage.download_file")
        return DownloadOutput(
            ref=out,
            synced=downloaded > 0,
            reason="downloaded" if downloaded else "skipped:hash_match",
        )

    # ── Directory / prefix ─────────────────────────────────────────────────
    prefix = norm_path.rstrip("/") + "/"
    # Listing carries per-object sizes, so large files chunk without a
    # per-file HEAD (BLDX-1513); it also records which objects have a
    # SHA-256 sidecar, so integrity verification costs no extra probe
    # (FND-306). Sidecars themselves are excluded by the helper. Unlike a
    # materialise, a download declares no file count: an empty prefix is an
    # empty directory, not a failed hand-off.
    data_objects = await list_data_objects(prefix, store=resolved, normalize=False)
    dest_dir = (
        Path(local_path)
        if local_path is not None
        else Path(tempfile.mkdtemp(dir=_default_materialize_dir()))
    )
    dest_dir.mkdir(parents=True, exist_ok=True)

    ref = FileReference(
        local_path=str(dest_dir),
        storage_path=prefix,
        is_durable=True,
        file_count=len(data_objects),
        tier=tier,
    )
    async with _materialize_guard(str(dest_dir)):
        out, downloaded = await _materialize_directory(
            resolved,
            ref,
            [(obj, None) for obj in data_objects],
            str(dest_dir),
            reuse=reuse,
        )
    reason = "downloaded" if downloaded > 0 else "skipped:hash_match"
    return DownloadOutput(ref=out, synced=downloaded > 0, reason=reason)
