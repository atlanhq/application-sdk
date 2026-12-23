"""FileReference persist / materialize operations.

A ``FileReference`` can be in one of two states:

* **Ephemeral** (``is_durable=False``): the data lives only on the local
  filesystem (``local_path`` is set).  This is safe to pass within a single
  activity, but cannot survive a Temporal payload round-trip because the
  remote worker won't have the file.

* **Durable** (``is_durable=True``): the data has been uploaded to the
  object store (``storage_path`` is set).  The reference can be serialised
  into a Temporal payload and materialised on any worker.

``persist_file_reference`` transitions ephemeral → durable.
``materialize_file_reference`` transitions durable → local (downloads the
file to a temp path when ``local_path`` is absent or cannot be verified).

SHA-256 sidecars
----------------
Both functions maintain a ``{path}.sha256`` sidecar alongside every file:

* **persist**: computes sha256 of the local file via streaming upload,
  writes ``{storage_path}.sha256`` to the store, and writes
  ``{local_path}.sha256`` locally.
* **materialize**: before downloading a single file, checks whether the
  local file (if present) already matches the stored sidecar.  If so,
  writes the local sidecar and returns without re-downloading.  Otherwise
  downloads the file via streaming, verifies integrity against the stored
  sidecar (if available), then writes the local sidecar.

For directory references, each file within the prefix is checked individually
against its local sidecar before downloading.  Files whose hash matches are
skipped; only changed or absent files are re-downloaded.

The conservative default is: **no stored sidecar → re-download**.  Once a
sidecar exists, subsequent calls on the same worker skip the download
entirely.
"""

from __future__ import annotations

import itertools
import os
import tempfile
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path, PurePath
from typing import TYPE_CHECKING

from application_sdk._runtime.offload import run_in_thread
from application_sdk._runtime.progress import current_progress_tracker
from application_sdk._storage_keys import (
    has_unsafe_segment,
    normalize_key,
    require_non_root_key,
)
from application_sdk.common._listing import safe_list_directory
from application_sdk.common.atomic import atomic_write
from application_sdk.contracts.types import FileReference
from application_sdk.storage._local_marker import (
    Fingerprint,
    file_fingerprint,
    fingerprinted,
    format_marker,
    hash_fingerprinted,
    marker_path,
    read_local_marker,
    trusted_digest,
)
from application_sdk.storage._locks import PathLockRegistry
from application_sdk.storage._manifest import (
    MANIFEST_SUFFIX,
    DirectoryManifest,
    ManifestEntry,
)

if TYPE_CHECKING:
    from obstore.store import ObjectStore

    from application_sdk.storage.batch import DataObject
    from application_sdk.storage.ops import BoundStore, ObjectMeta

from application_sdk.contracts.types import StorageTier
from application_sdk.errors._legacy_codes import STORAGE_HANDOFF_INCOMPLETE
from application_sdk.observability.logger_adaptor import get_logger
from application_sdk.storage import integrity
from application_sdk.storage.chunked import _discard_transfer_state
from application_sdk.storage.errors import (
    ObjectStoreNotProvidedError,
    StorageConfigError,
    StorageError,
    StorageIntegrityError,
    StorageNotFoundError,
    UnsafeUploadPathError,
)
from application_sdk.storage.transfer import _upload_from_store

__all__ = [
    "fetch",
    "materialize_file_reference",
    "persist_file_reference",
]


logger = get_logger(__name__)

# Files at or above this size emit transfer events at INFO; smaller files use DEBUG.
_INFO_LOG_THRESHOLD = 10 * 1024 * 1024  # 10 MiB


class _Reuse(Enum):
    """When the transfer engine may keep a local copy instead of downloading.

    ``materialize_file_reference`` and ``transfer.download`` share one engine
    (``_materialize_single_file`` / ``_materialize_directory``); this is the one
    policy on which they differ. A manifest digest, when there is one, always
    decides, whatever the policy.

    * ``VERIFIED`` — materialise: reuse a local copy that hashes to its local
      ``.sha256`` sidecar (directory) or to the stored digest (single file).
    * ``REMOTE_DIGEST`` — ``download(skip_if_exists=True)``: reuse a local copy
      only if it hashes to the stored digest; a local marker is not consulted,
      since the object may have changed since it was written.
    * ``NEVER`` — ``download(skip_if_exists=False)``: always download.
    """

    VERIFIED = "verified"
    REMOTE_DIGEST = "remote_digest"
    NEVER = "never"


class _Dedup(Enum):
    """When the upload engine may skip sending a file the store already holds.

    ``persist_file_reference`` and ``transfer.upload`` share one engine
    (``_persist_file`` / ``_persist_directory``); this is the one policy on
    which they differ — the upload-side counterpart of :class:`_Reuse`.

    * ``NEVER`` — persist, and ``upload(skip_if_exists=False)``: always upload.
    * ``REMOTE_DIGEST`` — ``upload(skip_if_exists=True)``: skip a file whose
      local bytes hash to the store's ``{key}.sha256`` sidecar, and only when
      the data object itself is in the store too (a sidecar can outlive its
      data). The local file is always hashed: its local marker only says what
      was uploaded or downloaded last time, not what the file holds now.
    """

    NEVER = "never"
    REMOTE_DIGEST = "remote_digest"


@dataclass(frozen=True)
class _StoreCopy:
    """One object a directory upload copies store-to-store, not from local disk.

    ``transfer.upload`` decides which objects these are (its cross-pod
    reconcile and its local-absent fallback); the engine moves them alongside
    the local files so the manifest, written last, covers both.
    """

    source_store: ObjectStore
    source: DataObject
    """The object as listed in *source_store* — the listing proves it is there."""
    rel: str
    """Its key relative to the target prefix, ``/``-separated."""


@dataclass(frozen=True)
class _Persisted:
    """What a directory pass through the upload engine produced."""

    file_count: int
    transferred: int
    """Files whose bytes crossed the wire; the rest were deduplicated."""
    manifest_path: str | None
    """``None`` when no manifest was asked for, or one entry's digest is unknown."""


# System directories that must never be uploaded.
_SENSITIVE_SYSTEM_PREFIXES = (
    "/etc/",
    "/proc/",
    "/sys/",
    "/dev/",
    "/root/",
    "/private/etc/",
)

# Hidden credential/config directories that must never be uploaded.
_SENSITIVE_DIR_NAMES = frozenset({".aws", ".ssh", ".gnupg", ".kube", ".vault"})

# File name prefixes for environment/secret files.
_SENSITIVE_FILE_PREFIXES = (".env",)


def _parse_blocked_paths() -> list[str]:
    """Parse ATLAN_UPLOAD_FILE_BLOCKED_PATHS env var (comma-separated patterns).

    Each pattern is returned in ``/`` form, whichever separator it was written
    with, to be matched by :func:`_is_user_blocked`.
    """
    val = os.environ.get("ATLAN_UPLOAD_FILE_BLOCKED_PATHS", "")
    return (
        [p.strip().replace("\\", "/") for p in val.split(",") if p.strip()]
        if val
        else []
    )


def _is_user_blocked(path: PurePath, patterns: list[str]) -> bool:
    """Whether *path* contains any ATLAN_UPLOAD_FILE_BLOCKED_PATHS pattern.

    A substring match, so both sides are put in one spelling first: the path
    by ``as_posix()``, the patterns by :func:`_parse_blocked_paths`. Matching
    against ``str(path)`` used the platform's separator, so on Windows a
    pattern written ``/custom/secrets/`` never matched anything.
    """
    full = path.as_posix()
    return any(pattern in full for pattern in patterns)


def _is_sensitive_component(part: str) -> bool:
    """Whether one path component is a credential directory or an ``.env*`` name.

    Compared component by component, never as a string, so it holds for
    either separator.
    """
    return part in _SENSITIVE_DIR_NAMES or part.startswith(_SENSITIVE_FILE_PREFIXES)


def _validate_upload_path(path: Path) -> None:
    """Block uploads from sensitive system paths, credential dirs, and env files.

    Checked on the root handed to the engine — the file, or the directory —
    so ``App.upload()`` and the interceptor's persist refuse the same paths
    (FND-3796). A protected system directory is refused itself as well as
    anything under it: ``/etc`` resolves without the trailing ``/`` the
    prefixes carry. Every component of the resolved path is checked, so a
    root under a credential directory or an ``.env*`` directory
    (``/tmp/.env.local/output``) is refused as well as a root that is one.
    The files a directory upload walks are checked too, by
    :func:`_list_upload_files`.
    """
    # Judged on the parts, not str(path): Path(".") has none, and the local
    # directory it names is a legitimate upload root.
    if has_unsafe_segment("/".join(path.parts)):
        raise UnsafeUploadPathError(unsafe_path=str(path))

    resolved = path.resolve()

    # The trailing "/" makes the directory itself match its own prefix, so
    # ``/etc`` is refused like ``/etc/passwd`` — without the separator check
    # loosening to ``/etcetera``. Unix system paths: on Windows nothing
    # resolves under them, by design.
    if (resolved.as_posix().rstrip("/") + "/").startswith(_SENSITIVE_SYSTEM_PREFIXES):
        raise UnsafeUploadPathError(unsafe_path=str(path))

    # Every component, not only the last and not only for a file: a directory
    # root inside ``.env.local/`` or ``.aws/`` carries what they hold.
    if any(_is_sensitive_component(part) for part in resolved.parts):
        raise UnsafeUploadPathError(unsafe_path=str(path))

    # User-defined blocked paths via ATLAN_UPLOAD_FILE_BLOCKED_PATHS (comma-separated).
    # Each entry is matched as a substring against the full resolved path.
    # e.g. ATLAN_UPLOAD_FILE_BLOCKED_PATHS="/custom/secrets/,.vault,.credentials"
    if _is_user_blocked(resolved, _parse_blocked_paths()):
        raise UnsafeUploadPathError(unsafe_path=str(path))


def _make_storage_path(
    ref: FileReference,
    *,
    output_path: str | None = None,
    suffix: str | None = None,
) -> str:
    """Generate a unique storage path for a single-file FileReference.

    Delegates to :meth:`StorageTier._make_file_ref_path`. *suffix* defaults to
    the local file's extension; the directory branch passes the manifest suffix.
    """
    from application_sdk.constants import (  # noqa: PLC0415 — circular: storage modules are imported transitively across the SDK
        APPLICATION_NAME,
    )

    if suffix is None:
        suffix = Path(ref.local_path).suffix if ref.local_path else ""
    return ref.tier._make_file_ref_path(
        suffix=suffix,
        run_prefix=output_path or "",
        app_name=APPLICATION_NAME,
    )


def _make_storage_prefix(ref: FileReference, *, output_path: str | None = None) -> str:
    """Generate a unique storage prefix for a directory FileReference.

    Delegates to :meth:`StorageTier._make_file_ref_prefix`.
    """
    from application_sdk.constants import (  # noqa: PLC0415 — circular: storage modules are imported transitively across the SDK
        APPLICATION_NAME,
    )

    return ref.tier._make_file_ref_prefix(
        run_prefix=output_path or "",
        app_name=APPLICATION_NAME,
    )


def _canonical_storage_path(value: str, *, field: str) -> str:
    """Return a ref's caller-supplied *value* as the key the store holds.

    The same normalisation ``App.upload`` and ``App.download`` apply
    (:func:`~application_sdk._storage_keys.normalize_key`): a leading ``/``,
    the ``./local/tmp`` staging prefix and backslashes go, so persist,
    materialize, upload and download agree on which key one ``storage_path``
    means. A trailing ``/`` is kept: it marks a directory prefix, and
    callers that know the ref names a single file strip it.

    Raises:
        StorageRootKeyError: *value* names the store root (``"/"``, the
            staging root): as a key or prefix that is every object in the
            store. Shared guard: :func:`~application_sdk._storage_keys.require_non_root_key`.
    """
    key = require_non_root_key(value, field=field)
    return key + "/" if value.endswith(("/", "\\")) else key


def _canonical_pin(key: str | None, storage_path: str | None) -> str | None:
    """The canonical persist pin: explicit *key*, else the ref's *storage_path*.

    ``None`` and ``""`` are both unset, as they always were here, and leave
    the key to the generated fallback. A set value is canonicalised by
    :func:`_canonical_storage_path`, which refuses the store root.
    """
    if key:
        return _canonical_storage_path(key, field="key")
    if storage_path:
        return _canonical_storage_path(storage_path, field="storage_path")
    return None


def _persist_target(ref: FileReference) -> str | None:
    """The store key or prefix persist will write *ref* to, if *ref* pins one.

    The pinned key :func:`persist_file_reference` uses with no explicit
    ``key``, in the form persist writes it: a file pinned to ``a/out/`` lands
    at the key ``a/out``, and a directory pinned to ``a/out`` lands under the
    prefix ``a/out/``. Those are different objects, so the two targets differ
    too. Whether *ref* is a directory is read from its ``local_path``, the
    same ``is_dir`` check persist makes. ``None`` means persist generates a
    fresh key, which no other ref can share.

    Raises:
        StorageRootKeyError: The pin names the store root, as persist itself
            would raise.
    """
    pinned = _canonical_pin(None, ref.storage_path)
    if not pinned:
        return None
    key = pinned.rstrip("/")
    is_dir = ref.local_path is not None and os.path.isdir(ref.local_path)
    return key + "/" if is_dir else key


def _with_storage_path(ref: FileReference, storage_path: str) -> FileReference:
    """*ref* with *storage_path*, copied only when it differs."""
    if ref.storage_path == storage_path:
        return ref
    return ref.model_copy(update={"storage_path": storage_path})


def _materialize_dedup_key(storage_path: str) -> str:
    """The canonical form of *storage_path*, for comparing two refs' paths.

    Unlike :func:`_canonical_storage_path` it never raises: a root path
    compares as ``""`` here, and materialize itself refuses it.
    """
    key = normalize_key(storage_path)
    return key + "/" if storage_path.endswith(("/", "\\")) and key else key


def _require_run_scoped_pin(
    ref: FileReference, pinned: str, output_path: str | None
) -> None:
    """Reject a run-scoped-tier directory pin that sits outside the run prefix.

    ``TRANSIENT`` and ``RETAINED`` data belongs to one run: cleanup deletes a
    tracked ``TRANSIENT`` ref's whole prefix at run end, and ``RETAINED`` is
    run-scoped by contract. Two runs pinning the same prefix outside their own
    run prefix (``shared/results/``) would write the same keys, and either
    run's cleanup would delete the other's data. The manifest makes leftovers
    inert, not a concurrently running neighbour. ``PERSISTENT`` pins are
    shared across runs by design and are never cleaned, so they are exempt.

    Without *output_path* there is no run to scope to (local scripts, tests),
    and no cleanup either, so the pin is accepted as given.

    Raises:
        StorageConfigError: If the pin escapes ``{output_path}/``.
    """
    if ref.tier is StorageTier.PERSISTENT or not output_path:
        return
    run_prefix = output_path.strip("/") + "/"
    if not (pinned.strip("/") + "/").startswith(run_prefix):
        raise StorageConfigError(
            f"Directory FileReference pins storage_path '{pinned}' outside its "
            f"run prefix '{run_prefix}'. {ref.tier.value.upper()} data is "
            f"run-scoped: pin it under the run prefix, or use "
            f"StorageTier.PERSISTENT for data shared across runs.",
            key=pinned,
        )


#: Per-destination mutex for the whole materialise-and-verify step.
#:
#: ``local_path`` is a deterministic function of (run, stage, entity), so
#: concurrent activities of one run share the destination by construction
#: (CONNECT-1126). Serialising on it is the dedupe mechanism, not the safety
#: mechanism — the transfer layer's atomic publish is what keeps concurrent
#: readers safe; the lock makes the second caller wait, re-check the
#: now-complete file against its sidecar, and skip the duplicate download.
#: A separate registry from the transfer layer's, so holding this guard and
#: calling into ``download_file_chunked`` never self-deadlocks.
_MATERIALIZE_LOCKS = PathLockRegistry("file_ref.materialize.lock_wait")

_materialize_lock = _MATERIALIZE_LOCKS.lock
_materialize_guard = _MATERIALIZE_LOCKS.guard


def _write_local_sidecar(
    local_path: str, sha256: str, fingerprint: Fingerprint | None
) -> None:
    """Write a local ``.sha256`` sidecar next to *local_path*.

    The marker records *sha256* with *fingerprint*, so a later same-pod
    materialise can trust it on a stat instead of re-reading the file
    (FND-4081; format in ``_local_marker``). *fingerprint* must be the stat of
    the bytes *sha256* was computed over — take it with
    ``_local_marker.fingerprinted`` around the read, never by stat-ing the
    file here, where a write since the hash would be blessed with the old
    digest. ``None`` writes a digest-only marker, which is never trusted on
    stat. Blocking (fsync): call it through ``run_in_thread``.

    Atomic even though the write is best-effort, and *because* it is: a
    truncated digest is not a missing sidecar, it is a wrong one. A later
    ``materialize`` would compare a good local file against a partial digest,
    conclude the file is stale, and re-download it every time — a silent,
    permanent tax rather than the visible failure a missing sidecar produces
    (FND-318).
    """
    try:
        marker = format_marker(sha256, fingerprint)
        with atomic_write(
            marker_path(local_path), operation="local sidecar write"
        ) as sidecar:
            sidecar.write(marker.encode())
    except Exception:
        logger.warning(
            "Sidecar write failed (best-effort, continuing without)", exc_info=True
        )


def _stamp_downloaded(local_path: str, sha256: str) -> None:
    """Stamp the marker of a file a download just published, with its stat now.

    Unlike a persist or a re-hash there is no earlier stat to bracket with:
    the file did not exist before the download published it. The stat taken
    here is of the hashed bytes because the destination is SDK-owned and held
    under the per-path materialise lock (or is a private temp name) from
    publish to stamp. Blocking: call it through ``run_in_thread``.
    """
    _write_local_sidecar(local_path, sha256, file_fingerprint(local_path))


def _list_upload_files(root: Path) -> list[Path]:
    """Every file a directory upload sends: the tree minus local ``.sha256`` markers.

    A local marker is a materialize-time cache key, not data. Uploaded, it
    would land on the store-side sidecar key of its own data file; with
    ``skip_if_exists`` the data file's dedup check could then read that
    sidecar, match, and skip the data upload entirely. Blocking (fsync +
    scandir): call it through ``run_in_thread``.

    Raises:
        UnsafeUploadPathError: If any file in the tree is one the guard
            refuses — see :func:`_validate_upload_tree`.
    """
    files = [
        fp for fp in safe_list_directory(root) if not integrity.is_sidecar_key(fp.name)
    ]
    _validate_upload_tree(root, files)
    return files


def _validate_upload_tree(root: Path, files: list[Path]) -> None:
    """Refuse a directory upload that would carry a credential or env file.

    Checking only the root let an ordinary output directory ship a ``.env``
    or a ``.aws/credentials`` that happened to sit inside it. Each file's
    path below *root* gets the same tests :func:`_validate_upload_path`
    applies to a root: no credential directory on the way down, no
    ``.env``-prefixed name, nothing matching ``ATLAN_UPLOAD_FILE_BLOCKED_PATHS``.
    Fail-closed: the whole upload is refused, naming the file, rather than
    silently dropping it from the hand-off. Symlinks never reach here —
    ``safe_list_directory`` does not follow them.
    """
    user_blocked = _parse_blocked_paths()
    resolved_root = root.resolve()
    for fp in files:
        rel = fp.relative_to(root)
        if any(_is_sensitive_component(part) for part in rel.parts):
            raise UnsafeUploadPathError(unsafe_path=str(fp))
        if user_blocked and _is_user_blocked(resolved_root / rel, user_blocked):
            raise UnsafeUploadPathError(unsafe_path=str(fp))


async def _persist_file(
    store: ObjectStore,
    local: Path,
    key: str,
    *,
    dedup: _Dedup,
    data_present: bool | None = None,
    sidecar_present: bool | None = None,
) -> tuple[str, bool]:
    """Upload one local file under *key* and stamp its local ``.sha256`` marker.

    The upload engine's per-file step, shared by ``persist_file_reference``
    and ``transfer.upload``. The store-side ``{key}.sha256`` sidecar is
    ``upload_file``'s job (FND-306); the local marker beside *local* is what
    lets a materialize of the returned ref on this worker reuse the file
    instead of downloading it back (FND-3796). No path guard here: callers
    check the root they were handed once, with :func:`_validate_upload_path`.

    *data_present* / *sidecar_present* carry what a listing of the target
    already established, so a directory pass pays no per-file probe; ``None``
    means unknown and the dedup check probes for itself.

    Returns ``(sha256, transferred)`` — the file's digest either way.
    """
    from application_sdk.storage.ops import (  # noqa: PLC0415 — circular: storage/__init__.py loads sibling modules
        exists,
        upload_file,
    )

    try:
        # data_present=False: nothing to dedup against, so skip the local hash too.
        if dedup is _Dedup.REMOTE_DIGEST and data_present is not False:
            hashed = await hash_fingerprinted(str(local))
            local_digest, local_fp = hashed.value, hashed.fingerprint
            remote_digest = await integrity.read_expected_digest(
                store, key, sidecar_present=sidecar_present
            )
            # Skipping the upload needs the file to have held still while
            # it was hashed; a write mid-hash makes the digest stale.
            if (
                hashed.stable
                and remote_digest == local_digest
                and (data_present or await exists(key, store=store, normalize=False))
            ):
                await run_in_thread(
                    _write_local_sidecar, str(local), local_digest, local_fp
                )
                return local_digest, False
        # The upload streams and hashes the file; the stat bracket around it
        # ties the marker's fingerprint to the bytes that were hashed.
        uploaded = await fingerprinted(
            str(local),
            lambda: upload_file(key, local_path=local, store=store, normalize=False),
        )
        sha256, uploaded_fp = uploaded.value, uploaded.fingerprint
        # compute_hash defaults to True, so the digest is always returned here.
        assert sha256 is not None
        await run_in_thread(_write_local_sidecar, str(local), sha256, uploaded_fp)
        return sha256, True
    finally:
        # One file resolved — uploaded or deduplicated — is one unit of
        # progress (ADR-0018): an idempotent retry that skips thousands of
        # matching files is doing real work and must not read as a stall.
        current_progress_tracker().mark_progress("storage.upload_file")


async def _list_target_objects(
    prefix: str, store: ObjectStore
) -> dict[str, DataObject] | None:
    """List the data objects already under a directory upload's target *prefix*.

    One LIST answers, for every file of a deduplicating directory upload,
    both whether its data object is in the store and whether its sidecar is —
    instead of a sidecar HEAD per file, plus a data HEAD per matching file.

    Returns ``None`` when the target cannot be listed (e.g. a policy that grants
    put/get but not list), so the caller falls back to per-file probes rather
    than failing an upload that never needed a LIST before.
    """
    from application_sdk.storage.batch import (  # noqa: PLC0415 — circular: storage/__init__.py loads sibling modules
        list_data_objects,
    )

    try:
        objects = await list_data_objects(prefix, store=store, normalize=False)
    except StorageError:
        logger.warning(
            "Could not list upload target prefix '%s' — falling back to "
            "per-file existence checks for skip_if_exists",
            prefix,
            exc_info=True,
        )
        return None
    return {obj.key: obj for obj in objects}


async def _persist_directory(
    store: ObjectStore,
    root: Path | None,
    files: list[Path],
    prefix: str,
    *,
    dedup: _Dedup,
    manifest_path: str | None,
    copies: list[_StoreCopy] | None = None,
    max_concurrency: int,
) -> _Persisted:
    """Upload a directory: *files* under *root*, plus *copies*, then the manifest.

    The upload engine's directory pass, shared by ``persist_file_reference``
    and ``transfer.upload`` (FND-3796). Each local file goes through
    :func:`_persist_file`, so it gets its store sidecar and its local marker;
    each :class:`_StoreCopy` goes through ``transfer._upload_from_store``.
    Transfers run concurrently, and the first failure cancels and drains the
    rest.

    Last, and only after every object landed, the manifest — the exact file
    set, with each digest and size — is written at *manifest_path*: its
    presence is the proof the hand-off is complete (FND-3762). It is skipped
    when *manifest_path* is ``None``, or when a copy's digest is unknown (a
    same-object copy reads no sidecar); the ref then lists, as before.

    Args:
        root: The directory *files* sit under, already checked with
            :func:`_validate_upload_path`; ``None`` when there is nothing local.
        files: From :func:`_list_upload_files` — no local markers.
        prefix: Target prefix, with or without a trailing ``/``.
    """
    from application_sdk.storage._concurrency import (  # noqa: PLC0415 — circular: storage/__init__.py loads sibling modules
        _run_bounded,
    )
    from application_sdk.storage.ops import (  # noqa: PLC0415 — circular: storage/__init__.py loads sibling modules
        _put,
    )

    base = prefix.rstrip("/") + "/" if prefix.strip("/") else ""
    copies = copies or []

    # One LIST of the target replaces the per-file sidecar HEAD and lets the
    # dedup check confirm each data object exists. An empty prefix would
    # list the whole store, so that case keeps the per-file probes.
    listed: dict[str, DataObject] | None = None
    if dedup is _Dedup.REMOTE_DIGEST and files and base:
        listed = await _list_target_objects(base, store)

    async def _one_local(file_path: Path) -> tuple[ManifestEntry, bool]:
        assert root is not None  # files is empty without a root
        relative = str(file_path.relative_to(root)).replace(os.sep, "/")
        key = f"{base}{relative}"
        data_present: bool | None = None
        sidecar_present: bool | None = None
        if listed is not None:
            obj = listed.get(key)
            data_present = obj is not None
            sidecar_present = obj.has_sidecar if obj is not None else False
        sha256, transferred = await _persist_file(
            store,
            file_path,
            key,
            dedup=dedup,
            data_present=data_present,
            sidecar_present=sidecar_present,
        )
        size = (await run_in_thread(file_path.stat)).st_size
        return (
            ManifestEntry(path=relative, sha256=sha256, size_bytes=size),
            transferred,
        )

    async def _one_copy(copy: _StoreCopy) -> tuple[ManifestEntry | None, bool]:
        transferred, _, sha256 = await _upload_from_store(
            copy.source_store,
            copy.source.key,
            store,
            f"{base}{copy.rel}",
            source_listed=True,
        )
        entry = (
            ManifestEntry(path=copy.rel, sha256=sha256, size_bytes=copy.source.size)
            if sha256 is not None
            else None
        )
        return entry, transferred

    results = await _run_bounded(
        itertools.chain(
            (_one_local(fp) for fp in files), (_one_copy(c) for c in copies)
        ),
        max_concurrency,
    )
    transferred = sum(1 for _, moved in results if moved)

    entries = [entry for entry, _ in results if entry is not None]
    if manifest_path is not None and base and len(entries) == len(results):
        manifest = DirectoryManifest(files=sorted(entries, key=lambda e: e.path))
        await _put(
            manifest_path, manifest.model_dump_json().encode(), store, normalize=False
        )
    elif manifest_path is not None:
        logger.debug(
            "No manifest for upload prefix '%s': the prefix is empty or a copied "
            "object's digest is unknown, so the ref lists the prefix",
            base,
        )
        manifest_path = None
    return _Persisted(
        file_count=len(results),
        transferred=transferred,
        manifest_path=manifest_path,
    )


async def persist_file_reference(
    store: ObjectStore,
    ref: FileReference,
    *,
    key: str | None = None,
    output_path: str | None = None,
) -> FileReference:
    """Upload the local file or directory referenced by *ref* to *store*.

    For single files, performs a streaming upload and writes a
    ``{storage_path}.sha256`` sidecar to the store and a
    ``{local_path}.sha256`` sidecar locally so that subsequent
    ``materialize_file_reference`` calls can verify integrity without
    re-downloading.

    For directories, walks the directory tree, uploads each file under the
    pinned or generated prefix, and writes per-file sidecars both to the store
    and locally, so a same-pod materialize of the prefix downloads nothing.
    Existing local ``.sha256`` sidecars in the tree are not uploaded. Last, it
    writes a manifest of the exact files (path, sha256, size) at a key outside
    the prefix and returns it as ``manifest_path``; consumers download exactly
    those files, so a pinned prefix reused across attempts is safe.

    Args:
        store: Destination obstore store.
        ref: An ephemeral ``FileReference`` with ``local_path`` set.
        key: Explicit object-store key (single file) or prefix
            (directory). Precedence: ``key`` → ``ref.storage_path`` →
            UUID-keyed ``file_refs/<uuid>`` fallback. Pass ``None``
            (default) to let ``ref.storage_path`` or the fallback decide.
        output_path: Run-scoped base prefix (e.g.
            ``artifacts/apps/{app}/workflows/{wf_id}/{run_id}``).  Required
            when ``ref.tier`` is ``StorageTier.RETAINED``; ignored otherwise.

    Returns:
        A new durable ``FileReference`` (``is_durable=True``) pointing to
        the same data in the store.

    Raises:
        StorageError: If ``ref.local_path`` is ``None`` or the upload fails.
        StorageConfigError: If a pinned directory ``storage_path`` falls
            outside the run prefix under *output_path*.
    """
    from application_sdk.constants import (  # noqa: PLC0415 — circular: storage modules are imported transitively across the SDK
        MAX_CONCURRENT_STORAGE_TRANSFERS,
    )

    if ref.is_durable:
        return ref  # already persisted — nothing to do

    if ref.local_path is None:
        raise StorageError(
            "Cannot persist FileReference: local_path is None",
            key=key,
        )

    local = Path(ref.local_path)
    # The same guard App.upload() applies: a task returning a ref to a
    # credentials directory must not have it uploaded either (FND-3796).
    _validate_upload_path(local)

    # Structured kwargs in the logger calls below are intentional: every key used
    # (storage_path, local_path, file_count, file_size_bytes, bytes_uploaded,
    # bytes_transferred_before_failure, sha256, tier, error_type, duration_ms) is
    # in _KNOWN_EXTRA_KEYS (logger_adaptor.py "FileReference transfers", lines 106-126).
    # _build_extra_dict promotes them to top-level OTLP attributes — indexed columns in
    # Grafana+ClickHouse. Do not rewrite to %-style; that would lose the promotion.
    if local.is_dir():  # noqa: ASYNC240 — one is_dir() stat to pick the directory-upload branch
        # ── Directory upload ───────────────────────────────────────────────
        # Same precedence as the single-file branch: explicit ``key`` →
        # pinned ``ref.storage_path`` → generated UUID prefix. A pinned
        # prefix is safe only because of the manifest the engine writes
        # last: a consumer reads exactly the manifest's entries, so leftovers
        # from an earlier attempt under the same prefix are inert (FND-3762).
        pinned = _canonical_pin(key, ref.storage_path)
        if pinned:
            _require_run_scoped_pin(ref, pinned, output_path)
        prefix = (
            pinned.rstrip("/") + "/"
            if pinned
            else _make_storage_prefix(ref, output_path=output_path)
        )
        # The manifest never lives inside the prefix: an older SDK lists the
        # prefix and would read it as data. It goes under the tier's
        # ``file_refs`` namespace rather than beside the prefix, because the
        # sibling of a pinned canonical prefix sits inside the parent tree a
        # publish step walks.
        manifest_path = _make_storage_path(
            ref, output_path=output_path, suffix=MANIFEST_SUFFIX
        )
        # run_in_thread keeps the blocking fsync + scandir off the event loop,
        # using the dedicated pool rather than asyncio's default executor.
        files = await run_in_thread(_list_upload_files, local)
        _t0 = time.monotonic()
        # conformance: ignore[L018] keys are in _KNOWN_EXTRA_KEYS; _build_extra_dict promotes them to indexed OTLP attributes — %-style would lose the promotion
        logger.info(
            "file_ref.persist.start",
            local_path=ref.local_path,
            storage_path=prefix,
            file_count=len(files),
            tier=str(ref.tier),
        )

        try:
            persisted = await _persist_directory(
                store,
                local,
                files,
                prefix,
                dedup=_Dedup.NEVER,
                manifest_path=manifest_path,
                max_concurrency=MAX_CONCURRENT_STORAGE_TRANSFERS,
            )
        except Exception as exc:
            # conformance: ignore[L018,L009] structured failure event; keys promoted to indexed OTLP attributes via _KNOWN_EXTRA_KEYS; distinct transfer-boundary telemetry not re-emitted by caller
            logger.error(
                "file_ref.persist.failed",
                storage_path=prefix,
                local_path=ref.local_path,
                error_type=type(exc).__name__,
                exc_info=True,
            )
            raise

        # conformance: ignore[L018] keys are in _KNOWN_EXTRA_KEYS; _build_extra_dict promotes them to indexed OTLP attributes — %-style would lose the promotion
        logger.info(
            "file_ref.persist.complete",
            storage_path=prefix,
            manifest_path=persisted.manifest_path,
            file_count=persisted.file_count,
            duration_ms=int((time.monotonic() - _t0) * 1000),
            tier=str(ref.tier),
        )
        return FileReference(
            local_path=ref.local_path,
            is_durable=True,
            storage_path=prefix,
            file_count=persisted.file_count,
            tier=ref.tier,
            manifest_path=persisted.manifest_path,
        )

    else:
        # ── Single file upload ─────────────────────────────────────────────
        # Precedence for the storage key:
        #   1. explicit ``key`` arg (caller-supplied at the persist site)
        #   2. ``ref.storage_path`` set by the activity that produced the
        #      ref — this is how SqlApp pins canonical keys like
        #      ``<run_prefix>/transformed/<entity>/entities.json`` so the
        #      downstream publish step can find the file by entity-type
        #      lookup instead of having to discover UUIDs under
        #      ``file_refs/``. Without this honour-path the activity
        #      interceptor would always auto-generate
        #      ``file_refs/<uuid>`` keys and assets would silently fall
        #      out of the publish set when ``upload_to_atlan``'s
        #      directory walk runs on a different pod than the
        #      transform that produced the file.
        #   3. ``_make_storage_path`` fallback (UUID-based, for refs that
        #      don't have a meaningful entity-type key).
        # A pin is a single-file key here: a trailing "/" would leave the data
        # at the stripped key but its sidecar at "{key}/.sha256" (FND-6124).
        pinned = _canonical_pin(key, ref.storage_path)
        storage_path = (
            pinned.rstrip("/")
            if pinned
            else _make_storage_path(ref, output_path=output_path)
        )
        _file_size = local.stat().st_size  # noqa: ASYNC240 — one stat for the file size that picks the log level
        _log = logger.info if _file_size >= _INFO_LOG_THRESHOLD else logger.debug
        _t0 = time.monotonic()
        _log(
            "file_ref.persist.start",
            local_path=ref.local_path,
            storage_path=storage_path,
            file_size_bytes=_file_size,
            tier=str(ref.tier),
        )

        try:
            sha256, _ = await _persist_file(
                store, local, storage_path, dedup=_Dedup.NEVER
            )
        except Exception as exc:
            # conformance: ignore[L018,L009] structured failure event; keys promoted to indexed OTLP attributes via _KNOWN_EXTRA_KEYS; distinct transfer-boundary telemetry not re-emitted by caller
            logger.error(
                "file_ref.persist.failed",
                storage_path=storage_path,
                local_path=ref.local_path,
                error_type=type(exc).__name__,
                bytes_uploaded=0,
                exc_info=True,
            )
            raise

        _log(
            "file_ref.persist.complete",
            storage_path=storage_path,
            bytes_uploaded=_file_size,
            duration_ms=int((time.monotonic() - _t0) * 1000),
            sha256=sha256,
            tier=str(ref.tier),
        )
        return FileReference(
            local_path=ref.local_path,
            is_durable=True,
            storage_path=storage_path,
            tier=ref.tier,
            size_bytes=_file_size,
        )


async def materialize_file_reference(
    store: ObjectStore,
    ref: FileReference,
    *,
    local_dir: str | None = None,
) -> FileReference:
    """Download the file or directory referenced by *ref* from *store* locally.

    Lists sub-keys under the path to decide whether *ref* is a directory
    prefix; on an empty listing — which a real single object at the exact key
    also produces — a HEAD on that key decides single file vs empty prefix.

    **Single file**: if ``ref.local_path`` is an existing *file* AND the
    stored sha256 sidecar confirms it is intact, the local sidecar is
    (re-)written and the function returns without downloading.

    **Directory with a manifest** (``ref.manifest_path`` set): the prefix is
    not listed. Exactly the manifest's files are fetched; each one whose local
    copy hashes to the manifest digest is skipped, the rest are downloaded and
    checked against it.

    **Directory without a manifest**: all files under the prefix are
    re-listed; each one whose local copy matches its local ``.sha256`` sidecar
    is skipped, the rest are downloaded. Fewer listed objects than
    ``ref.file_count`` fails (retryable); more only warns.

    **Empty prefix**: nothing under the prefix, and either no object at the
    exact key or only a 0-byte directory marker. A ref whose ``local_path`` is
    a directory and that declares ``file_count=0`` is returned unchanged,
    naming that (normally empty) directory. One that declares files fails
    (retryable): an empty listing is also what missing list permission looks
    like. With no local directory to hand back, ``StorageNotFoundError`` is
    raised as before.

    Args:
        store: Source obstore store.
        ref: A durable ``FileReference`` with ``storage_path`` set.
        local_dir: Optional directory for temp files/dirs. If ``None``, a
            ref with no ``local_path`` lands under the run's scratch directory
            (``{TEMPORARY_PATH}/{build_output_path()}``), which
            ``cleanup_files`` removes; outside an activity, under
            ``{TEMPORARY_PATH}/file-refs``.

    Returns:
        A ``FileReference`` with ``local_path`` pointing to the verified
        file or directory on the local filesystem.

    Raises:
        StorageNotFoundError: If the key resolves to no objects and *ref* has
            no local directory to hand back.
        StorageError: Retryable, if fewer objects are visible than the ref
            declares, or its manifest is not in the store.
        StorageIntegrityError: If downloaded data does not match the stored
            sidecar or the manifest digest, or the manifest is malformed.
        RunTempDirEscapeError: If a ref with no ``local_path`` and no
            *local_dir* would land outside ``TEMPORARY_PATH`` because the
            workflow ID carries ``..`` segments. Nothing is written.

    Concurrency: a stable destination — ``ref.local_path``, or the resolved
    directory — is serialised under a per-path lock (CONNECT-1126), so
    concurrent activities sharing one ref wait and reuse the file instead of
    downloading underneath each other. A ``local_path``-less single-file ref
    materialises to a fresh private temp name and needs no lock.
    """
    from application_sdk.storage.batch import (  # noqa: PLC0415 — circular: storage/__init__.py loads sibling modules
        list_data_objects,
    )
    from application_sdk.storage.ops import (  # noqa: PLC0415 — circular: storage/__init__.py loads sibling modules
        get_file_meta,
    )

    if not ref.is_durable or ref.storage_path is None:
        return ref  # nothing to materialise

    # Read the key the way upload and download do (FND-6124): "/a/f.json" and
    # "./local/tmp/a/f.json" name the object at "a/f.json". "", "/" and the
    # staging root name the whole store and are refused before any listing.
    storage_path = _canonical_storage_path(ref.storage_path, field="storage_path")
    ref = _with_storage_path(ref, storage_path)

    if ref.manifest_path is not None:
        # The producer named exactly which objects the hand-off covers, so the
        # prefix is not listed: retry leftovers and late writes under it are
        # ignored by construction, and there is no paginated LIST to pay.
        items = await _read_manifest_items(store, ref)
        local_directory = _resolve_local_directory(ref, local_dir)
        async with _materialize_guard(local_directory):
            out, _ = await _materialize_directory(store, ref, items, local_directory)
            return out

    # Determine single-file vs directory by listing sub-keys under the path.
    # Sizes come back with the listing so the directory branch can chunk large
    # files without a per-file HEAD (BLDX-1513).
    # The listing records which objects carry a ``{key}.sha256`` sidecar, so
    # the per-file integrity check below the transfer call costs no extra
    # existence probe (FND-306).
    data_objects = await list_data_objects(storage_path, store=store)

    if data_objects:
        # No manifest, so the listing is all there is. It is a lower bound
        # check only: an under-count is a hand-off that is not (yet) fully
        # visible, but an over-count is expected — hand-built directory refs
        # keep the default ``file_count=1`` whatever they hold.
        if len(data_objects) < ref.file_count:
            raise _handoff_not_visible(ref, found=len(data_objects))
        if len(data_objects) > ref.file_count:
            # conformance: ignore[L018] keys are in _KNOWN_EXTRA_KEYS; _build_extra_dict promotes them to indexed OTLP attributes — %-style would lose the promotion
            logger.warning(
                "file_ref.materialize.count_mismatch",
                storage_path=ref.storage_path,
                file_count=ref.file_count,
                files_listed=len(data_objects),
            )
        local_directory = _resolve_local_directory(ref, local_dir)
        async with _materialize_guard(local_directory):
            out, _ = await _materialize_directory(
                store,
                ref,
                [(obj, None) for obj in data_objects],
                local_directory,
            )
            return out

    # An empty listing does not mean "nothing is there". ``list_keys`` appends a
    # trailing slash before listing, so a real single object at the exact key
    # ALWAYS lists empty here; and some stores (notably GCS under conditional
    # IAM) return an empty listing when the caller merely lacks list permission.
    # The listing cannot tell either of those apart from a directory prefix
    # holding nothing — only a HEAD on the exact key can, so resolve it here and
    # route on that rather than on a local-filesystem guess. Routing on
    # ``Path(ref.local_path).is_dir()`` alone would answer a question about the
    # store with a fact about the local disk: a real single object whose
    # ``local_path`` happened to be a directory would be handed back
    # undownloaded.
    #
    # The HEAD is not new work on the hot path. The single-file branch has always
    # had to make it — the size picks chunked vs streaming, the etag version-pins
    # the range GETs — so it is made once here and handed down. Only the
    # empty-prefix path, which until now crashed, pays a round trip it did not
    # pay before.
    remote_meta = await get_file_meta(storage_path, store=store, normalize=False)

    # A HEAD that finds 0 bytes does not prove a single file either. Object
    # stores have no directories, so an empty one is represented by a 0-byte
    # marker object, and this SDK puts the marker for ``D/`` at the bare key
    # ``D`` — see ``delete_prefix``'s ``root_marker`` in batch.py. obstore strips
    # the trailing delimiter when it parses a key, so ``HEAD("D/")`` and
    # ``HEAD("D")`` are the same request and both find that marker, while the
    # listing under ``D/`` stays empty. A real empty object and a directory
    # marker are the same zero bytes at the same key, so no probe can separate
    # them; what separates them is the ref itself, below — only a ref that
    # already names a local directory is handed back.
    #
    # Note the asymmetry, which is the point of HEADing at all: a NON-empty
    # object at the exact key is a single file whatever the local path looks
    # like, and is downloaded. Only the 0-byte answer defers to the ref, and
    # there the alternative is not a better outcome — publishing zero bytes over
    # a directory destination can only fail.
    #
    # Keying on a trailing ``/`` in ``storage_path`` instead would miss half the
    # directory refs: ``_materialize_directory`` re-adds the delimiter itself
    # (``storage_path.rstrip("/") + "/"``), so a directory ref is not guaranteed
    # to carry one.
    local = Path(ref.local_path) if ref.local_path is not None else None

    if remote_meta is None or remote_meta.size == 0:
        # Nothing under the prefix, and at the exact key either no object at all
        # or only a marker's zero bytes. A ref whose ``local_path`` is a
        # directory is a directory-backed ref over an empty prefix — exactly the shape ``download()`` hands back for a prefix with
        # no objects (``local_path`` a fresh empty temp dir, ``file_count`` 0;
        # see transfer.py "Directory / prefix" branch). It must not reach the
        # single-file branch, which hashes ``local_path`` to decide whether it can
        # skip the download: hashing a directory raises ``IsADirectoryError`` out
        # of ``open(path, "rb")``.
        #
        # Returning the ref unchanged hands back the directory it already names.
        # The SDK does not decide what an empty hand-off MEANS — an empty upstream
        # is legitimate for one caller and a lost hand-off for the next — so the
        # consumer keeps that judgement, and gets a directory to make it with
        # instead of an exception from the storage layer.
        #
        # ``file_count`` is counted off the disk rather than assumed 0:
        # ``_materialize_directory`` does not prune extraneous local files
        # either, so a directory left behind by an earlier pass keeps its
        # contents, and this log must not assert they are not there.
        if local is not None and local.is_dir():
            # A ref that declares files is not satisfied by an empty listing:
            # GCS under conditional IAM lists empty without list permission,
            # and a consumer handed an empty directory would process nothing
            # without a word. Only a ref declaring zero files — the shape
            # ``download()`` returns for an empty prefix — gets it back.
            if ref.file_count > 0:
                raise _handoff_not_visible(ref, found=0)
            # Counted in a thread: a directory left by an earlier pass can hold
            # any number of entries (FND-4084).
            file_count = await run_in_thread(_count_entries, local)
            # conformance: ignore[L018] keys are in _KNOWN_EXTRA_KEYS; _build_extra_dict promotes them to indexed OTLP attributes — %-style would lose the promotion
            logger.debug(
                "file_ref.materialize.empty_prefix",
                storage_path=ref.storage_path,
                local_path=ref.local_path,
                file_count=file_count,
            )
            return ref
        # Nothing local to hand back, so fall through to the single-file
        # branch: with no object at all it raises StorageNotFoundError, whose
        # message names all three causes (the writer has not deposited yet, the
        # path is wrong, or the credentials lack list/read permission here), and
        # with a 0-byte object it materialises those zero bytes as before.

    # Routed as a single file: a trailing "/" no longer names a prefix, and
    # left on, it would point the sidecar check at "{key}/.sha256".
    ref = _with_storage_path(ref, storage_path.rstrip("/"))
    if ref.local_path is None:
        out, _ = await _materialize_single_file(
            store, ref, local_dir, remote_meta=remote_meta
        )
        return out
    async with _materialize_guard(ref.local_path):
        out, _ = await _materialize_single_file(
            store, ref, local_dir, remote_meta=remote_meta
        )
        return out


#: Under ``TEMPORARY_PATH``, where a path-less ref materialises when there is no
#: run to scope it to (a script, a test, a handler outside any activity).
_UNSCOPED_MATERIALIZE_DIRNAME = "file-refs"


def _default_materialize_dir() -> str:
    """The directory a ref with no ``local_path`` and no ``local_dir`` lands in.

    Inside an activity it is the run's scratch directory
    (``run_temp_dir()``), which ``cleanup_files`` removes by default, so a
    hand-off that carries only a ``storage_path`` does not outlive its run on
    the pod's disk (FND-4282). Outside one there is no run to clean up after,
    so it is ``{TEMPORARY_PATH}/file-refs`` — still under the SDK's temp root,
    never the system temp directory. Created if missing.

    ``RunTempDirEscapeError`` from ``run_temp_dir()`` (a workflow ID that would
    climb out of ``TEMPORARY_PATH``) is deliberately not caught: falling back
    would hide it, and writing there is what the check exists to stop.
    """
    from application_sdk import (  # noqa: PLC0415 — read at call time so a TEMPORARY_PATH redirect is honoured
        constants,
    )
    from application_sdk.execution._temporal._activity_errors import (  # noqa: PLC0415 — circular: execution imports storage
        WorkflowIdError,
        WorkflowRunIdError,
    )
    from application_sdk.execution._temporal.activity_utils import (  # noqa: PLC0415 — circular: execution imports storage
        run_temp_dir,
    )

    try:
        root = run_temp_dir()
    except (WorkflowIdError, WorkflowRunIdError):
        root = os.path.join(constants.TEMPORARY_PATH, _UNSCOPED_MATERIALIZE_DIRNAME)
    Path(root).mkdir(parents=True, exist_ok=True)
    return root


def _resolve_local_directory(ref: FileReference, local_dir: str | None) -> str:
    """Pick and create the local directory a directory ref materialises into."""
    if ref.local_path is not None:
        local_directory = ref.local_path
    elif local_dir is not None:
        local_directory = local_dir
    else:
        local_directory = tempfile.mkdtemp(dir=_default_materialize_dir())
    Path(local_directory).mkdir(parents=True, exist_ok=True)
    return local_directory


def _count_entries(directory: Path) -> int:
    """Number of entries directly under *directory*. Blocking: call it through ``run_in_thread``."""
    return sum(1 for _ in directory.iterdir())


def _handoff_not_visible(ref: FileReference, *, found: int) -> Exception:
    """Retryable error for a directory hand-off with fewer objects than declared.

    Retryable rather than a data-integrity failure: a short or empty listing is
    as often the store's view (eventual listing, an IAM condition that lists
    empty) as a lost upload, and the next attempt sees the store afresh. A
    hand-off that is really short keeps failing until retries run out.
    """
    err = StorageError(
        f"Directory FileReference '{ref.storage_path}' declares "
        f"{ref.file_count} file(s) but {found} are visible under the prefix. "
        f"Either the producer's upload is incomplete, or the store credentials "
        f"lack list permission on this location.",
        key=ref.storage_path,
    )
    # Keeps the AAF-STR-009 prefix in str() without the deprecated error_code=
    # keyword, which warns. Goes with the AAF codes in v4.0.0 (FND-4299).
    err._error_code = STORAGE_HANDOFF_INCOMPLETE
    return err


async def _fetch_manifest(
    store: BoundStore | ObjectStore, manifest_path: str
) -> DirectoryManifest | None:
    """Read and parse the manifest at *manifest_path*; ``None`` if absent.

    Raises:
        StorageIntegrityError: If the object is not a valid manifest.
    """
    from pydantic import (  # noqa: PLC0415 — keep pydantic.ValidationError import local to its only use
        ValidationError,
    )

    from application_sdk.storage.ops import (  # noqa: PLC0415 — circular: storage/__init__.py loads sibling modules
        _get_bytes,
    )

    raw = await _get_bytes(manifest_path, store, normalize=False)
    if raw is None:
        return None
    try:
        return DirectoryManifest.model_validate_json(raw)
    except ValidationError as exc:
        raise StorageIntegrityError(
            f"Object '{manifest_path}' is not a valid directory manifest. "
            f"Re-run the step that produced it.",
            key=manifest_path,
            check="manifest",
            cause=exc,
        ) from exc


async def _read_manifest_items(
    store: ObjectStore, ref: FileReference
) -> list[tuple[DataObject, str | None]]:
    """Fetch *ref*'s manifest and turn it into the exact objects to download."""
    from application_sdk.storage.batch import (  # noqa: PLC0415 — circular: storage/__init__.py loads sibling modules
        DataObject,
    )

    assert ref.manifest_path is not None and ref.storage_path is not None
    manifest = await _fetch_manifest(store, ref.manifest_path)
    if manifest is None:
        # Not a fallback to listing: the ref says a manifest exists, so a
        # listing could only pick up objects the producer did not hand off.
        raise StorageError(
            f"Directory FileReference '{ref.storage_path}' names manifest "
            f"'{ref.manifest_path}', which is not in the store. Either it is "
            f"not visible yet, or the store credentials lack read permission.",
            key=ref.manifest_path,
        )
    if len(manifest.files) < ref.file_count:
        raise StorageIntegrityError(
            f"Manifest '{ref.manifest_path}' lists {len(manifest.files)} "
            f"file(s) but the FileReference declares {ref.file_count}. Re-run "
            f"the step that produced it.",
            key=ref.manifest_path,
            check="manifest",
            expectation=f">= {ref.file_count} files",
            observed=f"{len(manifest.files)} files",
        )
    prefix = ref.storage_path.rstrip("/") + "/"
    return [
        (
            DataObject(
                key=prefix + entry.path,
                size=entry.size_bytes,
                etag=None,
                has_sidecar=False,
            ),
            entry.sha256,
        )
        for entry in manifest.files
    ]


# Structured kwargs in the logger calls of the two helpers below are intentional: every key used
# (storage_path, local_path, file_size_bytes, bytes_downloaded,
# bytes_transferred_before_failure, sha256, tier, file_count, files_skipped,
# files_downloaded, chunks_total, is_cache_hit, error_type, duration_ms) is
# in _KNOWN_EXTRA_KEYS (logger_adaptor.py "FileReference transfers", lines 106-126).
# _build_extra_dict promotes them to top-level OTLP attributes — indexed columns in
# Grafana+ClickHouse. Do not rewrite to %-style; that would lose the promotion.
async def _materialize_single_file(
    store: ObjectStore,
    ref: FileReference,
    local_dir: str | None,
    *,
    remote_meta: ObjectMeta | None = None,
    reuse: _Reuse = _Reuse.VERIFIED,
) -> tuple[FileReference, int]:
    """Materialise one durable single-file ref (see ``materialize_file_reference``).

    Returns the local ref and how many files were downloaded (0 on reuse).

    Callers with a stable ``ref.local_path`` hold the per-path materialise
    lock around this call; the fast-path re-check below is therefore the
    post-wait re-check that lets the second concurrent activity skip the
    duplicate download.

    Args:
        remote_meta: The :class:`ObjectMeta` HEAD on ``ref.storage_path`` that the
            dispatcher already made to route here, handed down so the same
            round trip is not made twice. ``None`` means "not supplied" and the
            HEAD is made below — the dispatcher never passes ``None``, because
            it only routes here once that HEAD has proved an object exists, so
            ``None`` reaches this only from a direct caller.
    """
    from application_sdk.constants import (  # noqa: PLC0415 — circular: storage modules are imported transitively across the SDK
        FILE_REF_CHUNK_CONCURRENCY,
        FILE_REF_CHUNK_SIZE_BYTES,
        FILE_REF_CHUNKED_THRESHOLD_BYTES,
    )
    from application_sdk.storage.ops import (  # noqa: PLC0415 — circular: storage/__init__.py loads sibling modules
        _get_file_meta_confirmed,
        download_file,
        download_file_chunked,
    )

    # ── Single file ────────────────────────────────────────────────────
    # Fast path: local file exists — validate before deciding to download.
    #
    # ``is_file()``, not ``exists()``: a directory also exists, and the very
    # next line opens this path to hash it. The caller already routes a
    # directory-backed ref away from here, so this is the second line of
    # defence for a ref that reaches this helper by another path.
    stored_hash: str | None = None
    if (
        reuse is not _Reuse.NEVER
        and ref.local_path is not None
        and Path(ref.local_path).is_file()  # noqa: ASYNC240 — one is_file() stat before the local-reuse check
    ):
        # Under VERIFIED a local marker whose stat fingerprint still matches
        # stands in for re-reading the file (FND-4081): a concurrent waiter on
        # the same multi-GB ref then pays a stat, not a full hash. The stored
        # digest still has to agree. REMOTE_DIGEST (``transfer.download``)
        # never consults the local marker, so it always hashes.
        local_hash = (
            await run_in_thread(trusted_digest, ref.local_path)
            if reuse is _Reuse.VERIFIED
            else None
        )
        # A trusted marker is already current; only a fresh hash re-stamps.
        restamp = local_hash is None
        local_fp: Fingerprint | None = None
        if local_hash is None:
            hashed = await hash_fingerprinted(ref.local_path)
            # A write during the hash leaves a digest of bytes the path may no
            # longer hold: no proof, so the file is downloaded.
            local_hash = hashed.value if hashed.stable else None
            local_fp = hashed.fingerprint
        stored_hash = await integrity.read_expected_digest(store, ref.storage_path)

        if stored_hash is not None and local_hash == stored_hash:
            # File is intact — stamp local sidecar and reuse.
            if restamp:
                await run_in_thread(
                    _write_local_sidecar, ref.local_path, local_hash, local_fp
                )
            # conformance: ignore[L018] keys are in _KNOWN_EXTRA_KEYS; _build_extra_dict promotes them to indexed OTLP attributes — %-style would lose the promotion
            logger.debug(
                "file_ref.materialize.skipped",
                storage_path=ref.storage_path,
                local_path=ref.local_path,
                is_cache_hit=True,
            )
            return ref, 0
        # Otherwise (no stored sidecar OR hash mismatch) fall through
        # to re-download — conservative since we cannot verify.

    # Use get_file_meta (HEAD) for two purposes: existence check (avoids
    # the ambiguous empty-listing → misleading 404 from download_file) and
    # threshold check for chunked vs streaming download.
    # list_keys() with empty result alone cannot distinguish "single
    # file at this exact key" from "no objects under this prefix":
    # list_keys appends a trailing slash so a real single file always
    # lists empty here, AND some stores (notably GCS with conditional
    # IAM) silently return an empty listing when the caller lacks
    # permission.
    #
    # The dispatcher makes exactly this HEAD to decide it should route here at
    # all, and hands the result down; only a direct caller leaves it unset.
    #
    # A miss here is terminal (``StorageNotFoundError`` is non-retryable), so it
    # is confirmed by a listing first: a gateway instance without routes
    # answers HEAD with a bodiless 404 for an object that exists.
    if remote_meta is None:
        remote_meta = await _get_file_meta_confirmed(
            ref.storage_path, store, normalize=False
        )
    remote_size = remote_meta.size if remote_meta is not None else None
    remote_etag = remote_meta.etag if remote_meta is not None else None
    if remote_size is None:
        raise StorageNotFoundError(
            f"FileReference path '{ref.storage_path}' resolved to no "
            f"objects under the prefix and no single file at the exact "
            f"key. Either the upstream writer has not deposited files "
            f"yet, the path is wrong, or the store credentials lack "
            f"list/read permission on this location.",
            key=ref.storage_path,
        )

    _is_chunked = remote_size >= FILE_REF_CHUNKED_THRESHOLD_BYTES
    _chunks_total = (
        max(
            1,
            (remote_size + FILE_REF_CHUNK_SIZE_BYTES - 1) // FILE_REF_CHUNK_SIZE_BYTES,
        )
        if _is_chunked
        else 1
    )
    _log = logger.info if remote_size >= _INFO_LOG_THRESHOLD else logger.debug
    _t0 = time.monotonic()
    _log(
        "file_ref.materialize.start",
        storage_path=ref.storage_path,
        file_size_bytes=remote_size,
        is_cache_hit=False,
        tier=str(ref.tier),
    )

    # Determine output path — only now, after the HEAD proved there is
    # something to fetch, so a missing key strands no temp file. owns_temp:
    # a fresh mkstemp name per call
    # means a resume checkpoint could never be reused on retry — disable
    # resume and clean up the partial + sidecar on failure. A stable
    # ref.local_path keeps the default (env-driven) resume behaviour so a
    # Temporal retry on the same pod fetches only the missing ranges.
    owns_temp = ref.local_path is None
    if ref.local_path is not None:
        out_path = ref.local_path
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    else:
        suffix = Path(ref.storage_path).suffix or ""
        if local_dir:
            Path(local_dir).mkdir(parents=True, exist_ok=True)  # noqa: ASYNC240 — one mkdir of the download dir before mkstemp
            fd, out_path = tempfile.mkstemp(suffix=suffix, dir=local_dir)
        else:
            fd, out_path = tempfile.mkstemp(
                suffix=suffix, dir=_default_materialize_dir()
            )
        os.close(
            fd
        )  # close immediately; this only reserves the destination name — the download stages in .sdk-partial/ and publishes over it

    try:
        # Dispatch to chunked (parallel range-GET) or single-stream download.
        if _is_chunked:
            sha256 = await download_file_chunked(
                ref.storage_path,
                local_path=out_path,
                store=store,
                chunk_size_bytes=FILE_REF_CHUNK_SIZE_BYTES,
                max_concurrent_chunks=FILE_REF_CHUNK_CONCURRENCY,
                compute_hash=True,
                normalize=False,
                # remote_size/etag already fetched via get_file_meta (HEAD)
                # above; reuse both so the chunked path doesn't HEAD a
                # second time and its range GETs are version-pinned.
                file_size=remote_size,
                etag=remote_etag,
                resume=False if owns_temp else None,
                # The local-file fast path above may already have fetched
                # the producer's digest; hand it down rather than making the
                # transfer layer re-read the sidecar. Verification itself
                # lives there now, so it fires for every download in the
                # SDK rather than only for FileReference (FND-306).
                expected_sha256=stored_hash,
            )
        else:
            sha256 = await download_file(
                ref.storage_path,
                local_path=out_path,
                store=store,
                compute_hash=True,
                normalize=False,
                expected_sha256=stored_hash,
            )

        if sha256 is None:
            raise StorageNotFoundError(
                f"FileReference storage path not found in store: {ref.storage_path}",
                key=ref.storage_path,
            )

        await run_in_thread(_stamp_downloaded, out_path, sha256)
    # conformance: ignore[E004] cleanup handler that always re-raises; BaseException so a cancelled transfer strands no owned temp either
    except BaseException as exc:
        if isinstance(exc, Exception):
            # conformance: ignore[L018,L009] structured failure event; keys promoted to indexed OTLP attributes via _KNOWN_EXTRA_KEYS; distinct transfer-boundary telemetry not re-emitted by caller
            logger.error(
                "file_ref.materialize.failed",
                storage_path=ref.storage_path,
                error_type=type(exc).__name__,
                bytes_transferred_before_failure=0,
                exc_info=True,
            )
        if owns_temp:
            # A fresh-named temp can never be resumed — don't strand the
            # partial file or its checkpoint sidecar (best-effort).
            try:
                Path(out_path).unlink(missing_ok=True)  # noqa: ASYNC240 — one unlink of a failed download's temp file, best-effort cleanup
                # The writer's own cleanup, so this site cannot drift from the
                # staging layout; it leaves the destination alone, which is why
                # that unlink is separate above.
                _discard_transfer_state(Path(out_path))
            except OSError:  # conformance: ignore[E002] best-effort cleanup of an unusable temp; original error re-raised below
                pass
        raise

    _log(
        "file_ref.materialize.complete",
        storage_path=ref.storage_path,
        bytes_downloaded=remote_size,
        duration_ms=int((time.monotonic() - _t0) * 1000),
        sha256=sha256,
        chunks_total=_chunks_total,
        tier=str(ref.tier),
    )
    return (
        FileReference(
            local_path=out_path,
            is_durable=True,
            storage_path=ref.storage_path,
            tier=ref.tier,
            store=ref.store,
            size_bytes=remote_size,
        ),
        1,
    )


async def _materialize_directory(
    store: ObjectStore,
    ref: FileReference,
    items: list[tuple[DataObject, str | None]],
    local_directory: str,
    *,
    reuse: _Reuse = _Reuse.VERIFIED,
) -> tuple[FileReference, int]:
    """Materialise a durable directory-prefix ref (see ``materialize_file_reference``).

    Returns the local ref and how many files were downloaded (the rest were
    reused under *reuse*).

    Callers hold the per-path materialise lock on *local_directory*, so two
    activities sharing one directory ref neither duplicate downloads nor
    share an in-flight chunked part file.

    Args:
        items: Each object to fetch, paired with the digest its manifest
            records, or ``None`` when the objects came from a listing. With a
            manifest digest the local copy is reused only if it hashes to that
            digest, and a download that does not is rejected — independent of
            the deployment verify switch, because the digest is what makes a
            pinned prefix safe against a late overwrite.
    """
    from application_sdk.constants import (  # noqa: PLC0415 — circular: storage modules are imported transitively across the SDK
        FILE_REF_CHUNK_CONCURRENCY,
        FILE_REF_CHUNK_SIZE_BYTES,
    )
    from application_sdk.storage.ops import (  # noqa: PLC0415 — circular: storage/__init__.py loads sibling modules
        _safe_join_under,
        download_file_chunked,
    )

    assert ref.storage_path is not None  # dispatcher returns early on bare refs

    data_keys = [obj.key for obj, _ in items]

    _t0 = time.monotonic()
    # conformance: ignore[L018] keys are in _KNOWN_EXTRA_KEYS; _build_extra_dict promotes them to indexed OTLP attributes — %-style would lose the promotion
    logger.info(
        "file_ref.materialize.start",
        storage_path=ref.storage_path,
        file_count=len(data_keys),
        is_cache_hit=False,
        tier=str(ref.tier),
    )

    prefix = ref.storage_path.rstrip("/") + "/"

    async def _download_one(obj: DataObject, expected_sha256: str | None) -> bool:
        """Download one file from the prefix. Returns True if skipped (cache hit).

        One file resolved — reused or downloaded — is one unit of progress
        (ADR-0018), so a large directory keeps the stall watchdog fed.
        """
        try:
            return await _download_one_unmarked(obj, expected_sha256)
        finally:
            current_progress_tracker().mark_progress("storage.download_file")

    async def _download_one_unmarked(
        obj: DataObject, expected_sha256: str | None
    ) -> bool:
        key = obj.key
        rel = key.removeprefix(prefix)
        # Reject keys whose resolved path escapes local_directory.
        dest_path = _safe_join_under(local_directory, rel)
        dest = str(dest_path)
        dest_path.parent.mkdir(parents=True, exist_ok=True)

        # Per-file sidecar fast-path: skip re-download when the local
        # file and its sidecar both exist and their hashes agree.
        # This makes same-pod retries (Temporal heartbeat timeouts,
        # OOM recoveries on the same node) free after the first pass.
        # With a manifest the reference digest is the manifest's, not the
        # local sidecar's: a file left by an earlier pass agrees with its own
        # sidecar and may still not be the file this hand-off names.
        if (
            reuse is not _Reuse.NEVER or expected_sha256 is not None
        ) and dest_path.exists():
            try:
                # REMOTE_DIGEST asks the store and nothing else: a local
                # marker only says what was downloaded last time, and the
                # object may have been overwritten since. No stored digest
                # means no proof, so the file is downloaded.
                reference: str | None
                if expected_sha256 is not None:
                    reference = expected_sha256
                elif reuse is _Reuse.REMOTE_DIGEST:
                    reference = await integrity.read_expected_digest(
                        store, key, sidecar_present=obj.has_sidecar
                    )
                else:
                    marker = await run_in_thread(read_local_marker, dest)
                    reference = marker.sha256 if marker is not None else None
                # Under VERIFIED a marker whose stat fingerprint still matches
                # is the file's digest without a re-read (FND-4081); it is
                # then compared to the reference like a fresh hash would be.
                local_hash = (
                    await run_in_thread(trusted_digest, dest)
                    if reference is not None and reuse is _Reuse.VERIFIED
                    else None
                )
                hashed = reference is not None and local_hash is None
                local_fp: Fingerprint | None = None
                if hashed:
                    bracketed = await hash_fingerprinted(dest)
                    # A write during the hash proves nothing: download.
                    local_hash = bracketed.value if bracketed.stable else None
                    local_fp = bracketed.fingerprint
                if reference is not None and local_hash == reference:
                    # Re-stamp after a full hash, so a digest-only (pre-
                    # FND-4081) or stale-stat marker is trusted next time.
                    if hashed:
                        await run_in_thread(
                            _write_local_sidecar, dest, local_hash, local_fp
                        )
                    # conformance: ignore[L018] keys are in _KNOWN_EXTRA_KEYS; _build_extra_dict promotes them to indexed OTLP attributes — %-style would lose the promotion
                    logger.debug(
                        "file_ref.materialize.skipped",
                        storage_path=key,
                        local_path=dest,
                        is_cache_hit=True,
                    )
                    return True
            # conformance: ignore[E004] sidecar integrity probe; failure is benign and logged at debug before falling through to re-download
            except Exception:
                # conformance: ignore[L018] keys are in _KNOWN_EXTRA_KEYS; _build_extra_dict promotes them to indexed OTLP attributes — %-style would lose the promotion
                logger.debug(
                    "file_ref.materialize.sidecar_check_failed",
                    storage_path=key,
                    local_path=dest,
                    exc_info=True,
                )
                # fall through to re-download

        # Chunk large files (bounded parallel range GETs, each with its own
        # timeout / retry budget) and stream small ones — passing the
        # listing's size so no per-file HEAD is issued. This is the same
        # reliability the single-file branch already has (BLDX-1513); before
        # this, a multi-hundred-MB file inside a directory ref (e.g. a
        # connection-cache SQLite) streamed in one GET and died on the
        # overall-request timeout.
        sha256 = await download_file_chunked(
            key,
            local_path=dest,
            store=store,
            chunk_size_bytes=FILE_REF_CHUNK_SIZE_BYTES,
            max_concurrent_chunks=FILE_REF_CHUNK_CONCURRENCY,
            compute_hash=True,
            normalize=False,
            file_size=obj.size,
            etag=obj.etag,
            sidecar_present=obj.has_sidecar,
            expected_sha256=expected_sha256,
        )
        if expected_sha256 is not None and sha256 is not None:
            # The transfer layer skips this when verification is switched off
            # deployment-wide; the manifest check must not be.
            integrity.check_transfer_digest(
                "download",
                key,
                expected=expected_sha256,
                actual=sha256,
                local_path=dest,
            )
        if sha256 is not None:
            await run_in_thread(_stamp_downloaded, dest, sha256)
        return False

    try:
        from application_sdk.constants import (  # noqa: PLC0415
            MAX_CONCURRENT_STORAGE_TRANSFERS,
        )
        from application_sdk.storage._concurrency import _run_bounded  # noqa: PLC0415

        results = await _run_bounded(
            (_download_one(obj, digest) for obj, digest in items),
            MAX_CONCURRENT_STORAGE_TRANSFERS,
        )
        skipped = sum(results)
    except Exception as exc:
        # conformance: ignore[L018,L009] structured failure event; keys promoted to indexed OTLP attributes via _KNOWN_EXTRA_KEYS; distinct transfer-boundary telemetry not re-emitted by caller
        logger.error(
            "file_ref.materialize.failed",
            storage_path=ref.storage_path,
            error_type=type(exc).__name__,
            bytes_transferred_before_failure=0,
            exc_info=True,
        )
        raise

    # conformance: ignore[L018] keys are in _KNOWN_EXTRA_KEYS; _build_extra_dict promotes them to indexed OTLP attributes — %-style would lose the promotion
    logger.info(
        "file_ref.materialize.complete",
        storage_path=ref.storage_path,
        file_count=len(data_keys),
        files_skipped=skipped,
        files_downloaded=len(data_keys) - skipped,
        duration_ms=int((time.monotonic() - _t0) * 1000),
        tier=str(ref.tier),
    )
    return (
        FileReference(
            local_path=local_directory,
            is_durable=True,
            storage_path=ref.storage_path,
            file_count=len(data_keys),
            tier=ref.tier,
            manifest_path=ref.manifest_path,
            store=ref.store,
        ),
        len(data_keys) - skipped,
    )


async def fetch(
    ref: FileReference,
    store: ObjectStore | None = None,
) -> FileReference:
    """Materialize a single durable ``FileReference`` on demand.

    Intended for ``Lazy``-marked fields that were not auto-downloaded before
    the activity ran.  Call this inside the activity body when the file is
    actually needed:

        async def my_task(self, inp: MyInput) -> MyOutput:
            if need_heavy_artifact:
                ref = await fetch(inp.heavy_artifact, store)
                # ref.local_path is now set

    Repeated calls are cheap — ``materialize_file_reference`` checks the
    local SHA-256 sidecar and skips re-downloading if the file is intact.

    Args:
        ref: A durable ``FileReference``.  If not durable, returned as-is.
        store: Object store to download from.  If ``None``, resolved from the
            current activity's infrastructure context — the upstream store for
            a ``store=UPSTREAM`` ref, the deployment store otherwise — which
            requires the call to originate inside an activity.

    Returns:
        A ``FileReference`` with ``local_path`` set to the downloaded file.

    Raises:
        ObjectStoreNotProvidedError: If *store* is ``None`` and no infrastructure store is
            available (i.e. called outside an activity without an explicit store).
    """
    if not ref.is_durable:
        return ref

    if store is None:
        from application_sdk.infrastructure.context import (  # noqa: PLC0415 — deferred: infrastructure context is only available at runtime inside an activity
            get_infrastructure,
        )

        infra = get_infrastructure()
        if infra is None or infra.storage is None:
            raise ObjectStoreNotProvidedError()
        from application_sdk.storage.file_ref_sync import (  # noqa: PLC0415 — circular: file_ref_sync imports this module
            _resolve_ref_store,
        )

        store = _resolve_ref_store(ref, infra.storage, infra.upstream_storage)

    return await materialize_file_reference(store, ref)
