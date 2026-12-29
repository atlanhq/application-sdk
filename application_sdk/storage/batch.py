"""Batch and prefix storage operations.

Higher-level operations that work on groups of objects (prefixes, directories).
These build on the single-object primitives in :mod:`storage.ops`.

Batch upload/download
---------------------
* ``upload_prefix(local_dir, prefix)``     — upload a directory tree
* ``download_prefix(prefix, local_dir)``   — download a prefix tree
* ``upload_file_from_bytes(key, content)``  — deprecated; use ``ops.upload_bytes``
* ``delete_prefix(prefix)``                — delete all objects under prefix
* ``list_keys(prefix)``                    — list object keys under prefix
* ``list_folders(prefix)``                 — list folder names one level under prefix

These two are deliberately not on the ``FileReference`` engines that
``persist`` / ``transfer.upload`` and ``materialize`` / ``transfer.download``
share (FND-3796). They mirror state directories (RocksDB, DuckDB, parquet
datasets) for readers that glob the tree, so they must not leave local
``.sha256`` markers or write a manifest, and ``download_prefix`` keeps its own
etag sync index, strip/full layouts and suffix filter. The engines' value —
markers, manifest digests, the per-path materialize lock — is what a mirror
must not have. Both already share the transfer primitives (``upload_file`` /
``download_file_chunked``) and the sidecar verification.

``CloudStore.upload_dir`` and ``CloudStore.download(prefix=...)`` run on the
same engines (``_upload_tree`` / ``_download_listed``) with the sidecar
protocol switched off, since a customer bucket does not take part in it.

Param order convention: source first, destination second.
``upload_prefix(local_dir, prefix)`` and ``download_prefix(prefix, local_dir)``
both follow this — the data source is always the first positional argument.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

import msgspec
import obstore

from application_sdk._deprecation import deprecated
from application_sdk._runtime.offload import run_in_thread
from application_sdk._storage_keys import require_non_root_key
from application_sdk.common._listing import (
    SYNC_INDEX_DIRNAME,
    has_internal_component,
    prune_internal_dirs,
)
from application_sdk.common.atomic import atomic_write
from application_sdk.observability.logger_adaptor import get_logger
from application_sdk.storage import _settings
from application_sdk.storage._concurrency import _run_bounded, _run_drained
from application_sdk.storage._ops_seam import _past_gateway_no_route
from application_sdk.storage._positional import keyword_only_after
from application_sdk.storage.errors import StorageConfigError, StorageError

# Sidecar naming is owned by ``storage.integrity`` — the module that also reads
# and writes them. Re-exported here (``batch.SIDECAR_SUFFIX`` /
# ``batch.is_sidecar_key``) because the listing filters are the historical
# import site and ``application_sdk.storage`` re-exports both from batch.
from application_sdk.storage.integrity import (
    SIDECAR_SUFFIX as SIDECAR_SUFFIX,  # re-export
)
from application_sdk.storage.integrity import is_sidecar_key, sidecar_key
from application_sdk.storage.ops import (
    ObjectMeta,
    _is_local_dir_collision,
    _is_not_found,
    _LegacyListedObject,
    _list_items,
    _normalize_listing_prefix,
    _resolve_store,
    _safe_join_under,
    _storage_error_for,
    download_file_chunked,
    normalize_key,
    upload_bytes,
    upload_file,
)
from application_sdk.storage.ops import delete as _delete_object

if TYPE_CHECKING:
    from obstore.store import ObjectStore

    from application_sdk.storage.ops import BoundStore

__all__ = [
    "DataObject",
    "delete_prefix",
    "download_prefix",
    "list_data_keys",
    "list_data_keys_with_meta",
    "list_data_objects",
    "list_folders",
    "list_keys",
    "list_keys_with_meta",
    "upload_file",
    "upload_file_from_bytes",
    "upload_prefix",
]


logger = get_logger(__name__)


# The post-listing passes below run through run_in_thread: each is one pass
# (or a sort) over the whole listing with no await in between, which at 100k
# keys holds the event loop, and with it the activity heartbeat.


def _sorted_keys(items: list[tuple[str, int, str | None]], suffix: str) -> list[str]:
    """Sort listed keys, keeping only those ending in *suffix* (case-insensitive)."""
    lsuffix = suffix.lower()
    return sorted(
        path for path, _, _ in items if not lsuffix or path.lower().endswith(lsuffix)
    )


def _sorted_items(
    items: list[tuple[str, int, str | None]], suffix: str
) -> list[_LegacyListedObject]:
    """Sort listed ``(key, size, etag)`` items, filtered by *suffix* as above."""
    lsuffix = suffix.lower()
    return [
        _LegacyListedObject(key=key, size=size, etag=etag)
        for key, size, etag in sorted(items)
        if not lsuffix or key.lower().endswith(lsuffix)
    ]


@keyword_only_after("prefix")
async def list_keys(
    prefix: str = "",
    store: BoundStore | ObjectStore | None = None,
    *,
    suffix: str = "",
    normalize: bool = True,
    include_markers: bool = False,
) -> list[str]:
    """List all object keys under *prefix*.

    When *store* is omitted the store is resolved from the current
    infrastructure context (see :func:`~storage.ops._resolve_store`).

    Args:
        prefix: Key prefix to filter by.  Empty string lists all keys.
            Normalised by default (see :func:`normalize_key`).  A trailing
            ``/`` is preserved (or added) after normalisation so that prefix
            matching never bleeds into sibling directories
            (e.g. ``"artifacts"`` won't match ``"artifacts_backup/"``).
        store: An obstore-compatible store instance, or ``None`` to use the
            store from the current infrastructure context.
        suffix: Optional file extension or suffix filter.  When set, only
            keys whose path ends with this string are returned
            (e.g. ``".parquet"``).  The match is case-insensitive.
        normalize: When ``True`` (default), normalise *prefix* before use.
            Pass ``False`` to use *prefix* exactly as supplied.
        include_markers: When ``False`` (default), zero-byte objects that act
            as GCS-style directory markers (i.e. they have at least one child
            key under them) and S3 ``folder/`` markers with no children are
            excluded from results.  Pass ``True`` to
            bypass this filter and receive every object including markers —
            useful when the caller needs to operate on all objects regardless
            of size (e.g. ``delete_prefix``).

    Returns:
        Sorted list of matching object keys.  By default, zero-byte objects
        that act as GCS-style directory markers are excluded, and so are S3
        ``folder/`` markers with no children (a zero-byte key whose HEAD is
        not found and that lists under its own path); other zero-byte files
        with no children are returned normally.  A zero-byte object is only identified as a GCS-style
        marker if its children appear in the same listing call (i.e. they share the
        requested *prefix*).

    Raises:
        StorageError: If the listing fails.
        ObjectStoreNotProvidedError: If *store* is ``None`` and no infrastructure store is set.
    """
    resolved = _resolve_store(store)
    prefix = _normalize_listing_prefix(prefix, normalize)

    try:
        items = await _list_items(
            resolved,
            prefix or None,
            include_markers=include_markers,
            suffixes=(suffix,) if suffix else (),
        )
        return await run_in_thread(_sorted_keys, items, suffix)
    # conformance: ignore[E004] always re-raises as StorageError; no logging needed at this layer
    except Exception as exc:
        raise _storage_error_for(
            exc, prefix, f"Failed to list keys with prefix '{prefix}'", resolved
        ) from exc


async def list_folders(
    prefix: str = "",
    *,
    store: BoundStore | ObjectStore | None = None,
    normalize: bool = True,
) -> list[str]:
    """List the names of the folders directly under *prefix*, one level deep.

    A folder is what the store reports as a common prefix: with
    ``state/snowflake/1/a.parquet`` and ``state/snowflake/2/x/b.parquet`` in
    the store, ``"state/snowflake/"`` gives ``["1", "2"]``, and the keys of
    folder ``1`` are under ``"state/snowflake/1/"``. A key that sits directly
    under *prefix* is not a folder.

    This is a delimiter listing: the store sends the folder names and the keys
    directly under *prefix*, never the keys inside the folders. Use it instead
    of deriving folder names from :func:`list_keys`.

    Args:
        prefix: Key prefix to look under. Empty string lists the top-level
            folders. Normalised by default (see :func:`normalize_key`). A
            prefix matches whole path segments with or without a trailing
            ``/``, so ``"state/snow"`` never matches ``"state/snowflake/"``.
        store: An obstore-compatible store instance, or ``None`` to use the
            store from the current infrastructure context.
        normalize: When ``True`` (default), normalise *prefix* before use.
            Pass ``False`` to use *prefix* exactly as supplied.

    Returns:
        Sorted folder names: the last path segment of each, with no slash.
        Empty when *prefix* does not exist or holds only keys. An S3
        ``folder/`` or GCS console marker counts as a folder, and so does an
        empty directory on the local store. :func:`list_keys` skips those
        markers, so it can return ``[]`` for a folder named here. The local
        store keeps a directory after its keys are deleted, so there a folder
        stays listed until the directory itself is removed.

    Raises:
        StorageError: If the listing fails, or if the store (or a proxy in
            front of it) ignored the delimiter and returned keys nested below
            *prefix*, instead of returning ``[]`` as if there were no folders.
        ObjectStoreNotProvidedError: If *store* is ``None`` and no infrastructure store is set.
    """
    resolved = _resolve_store(store)
    prefix = _normalize_listing_prefix(prefix, normalize)

    try:
        listing = await _past_gateway_no_route(
            "list",
            prefix,
            lambda: obstore.list_with_delimiter_async(resolved, prefix=prefix or None),
        )
    except Exception as exc:
        raise _storage_error_for(
            exc, prefix, f"Failed to list folders with prefix '{prefix}'", resolved
        ) from exc
    nested = _first_nested_object(prefix, (obj["path"] for obj in listing["objects"]))
    if nested is not None:
        # A store, or a proxy in front of it, that drops the delimiter answers
        # with every key below the prefix and no folders at all; returning
        # that as "no folders" would be indistinguishable from an empty prefix.
        raise StorageError(
            f"Failed to list folders with prefix '{prefix}': the store ignored "
            f"the '/' delimiter and returned the nested key '{nested}'",
            key=prefix,
            suggested_action=(
                "Check that every proxy between the app and the object store "
                "forwards the listing's delimiter parameter"
            ),
        )
    return sorted(path.rpartition("/")[2] for path in listing["common_prefixes"])


def _first_nested_object(prefix: str, paths: Iterable[str]) -> str | None:
    """The first of *paths* that sits more than one level below *prefix*, if any.

    A delimiter listing returns only the keys directly under *prefix* as
    objects, so any object with a further ``/`` after it means the delimiter
    was not applied. A path outside *prefix* (an S3 marker for the prefix
    itself, listed without its slash) is not evidence either way.
    """
    base = prefix.rstrip("/") + "/" if prefix else ""
    for path in paths:
        if path.startswith(base) and "/" in path[len(base) :]:
            return path
    return None


@keyword_only_after("prefix")
async def list_keys_with_meta(
    prefix: str = "",
    store: BoundStore | ObjectStore | None = None,
    *,
    suffix: str = "",
    normalize: bool = True,
) -> list[_LegacyListedObject]:
    """Like :func:`list_keys`, but return an :class:`ObjectMeta` per key.

    The listing already carries each object's size and etag, so callers that
    need to decide *per file* whether to chunk a download (large object) or
    stream it (small object) — and to version-pin the chunked range GETs —
    can do so without a follow-up HEAD per key (BLDX-1513 / BLDX-1523).
    ``etag`` may be ``None`` on stores that don't provide one. Use
    :func:`list_data_objects` instead to drop the ``.sha256`` sidecars and
    learn which data objects have one.
    Directory-marker filtering, suffix filtering, and sort order match
    :func:`list_keys`.

    Raises:
        StorageError: If the listing fails.
        ObjectStoreNotProvidedError: If *store* is ``None`` and no infrastructure store is set.
    """
    resolved = _resolve_store(store)
    prefix = _normalize_listing_prefix(prefix, normalize)

    try:
        items = await _list_items(
            resolved, prefix or None, suffixes=(suffix,) if suffix else ()
        )
        return await run_in_thread(_sorted_items, items, suffix)
    # conformance: ignore[E004] always re-raises as StorageError; no logging needed at this layer
    except Exception as exc:
        raise _storage_error_for(
            exc, prefix, f"Failed to list keys with prefix '{prefix}'", resolved
        ) from exc


@dataclass(frozen=True, slots=True)
class DataObject(ObjectMeta):
    """One data object from a listing, with everything a transfer needs.

    An :class:`~application_sdk.storage.ops.ObjectMeta` (``key``, ``size``,
    ``etag``) plus ``has_sidecar``.

    ``has_sidecar`` is free here and expensive later: the listing has already
    enumerated every key under the prefix, including the ``{key}.sha256``
    sidecars, so pairing them up costs one in-memory pass. A download that does
    not carry the answer forward has to probe for the sidecar per file instead
    — one extra round trip each, on a path that runs thousands of times.
    """

    has_sidecar: bool


@keyword_only_after("prefix")
async def list_data_objects(
    prefix: str = "",
    store: BoundStore | ObjectStore | None = None,
    *,
    normalize: bool = True,
) -> list[DataObject]:
    """List data objects under *prefix*, pairing each with its sidecar flag.

    The single listing pass every sidecar-aware helper is built on: it applies
    the ``is_sidecar_key`` exclusion once and records, per surviving data
    object, whether its integrity sidecar was in the same listing.

    Returns:
        Sorted list of :class:`DataObject` for data objects only.
    """
    items = await list_keys_with_meta(prefix, store=store, normalize=normalize)
    return await run_in_thread(_pair_sidecars, items)


def _pair_sidecars(items: list[_LegacyListedObject]) -> list[DataObject]:
    """Build a :class:`DataObject` per data key, flagging its sidecar's presence."""
    all_keys = {item.key for item in items}
    return [
        DataObject(
            key=item.key,
            size=item.size,
            etag=item.etag,
            has_sidecar=sidecar_key(item.key) in all_keys,
        )
        for item in items
        if not is_sidecar_key(item.key)
    ]


@keyword_only_after("prefix")
async def list_data_keys(
    prefix: str = "",
    store: BoundStore | ObjectStore | None = None,
    *,
    normalize: bool = True,
) -> list[str]:
    """List data object keys under *prefix*, excluding SHA-256 sidecars.

    Thin wrapper over :func:`list_keys` that drops ``{key}.sha256`` sidecar
    entries, so callers enumerating a directory's *content* (upload reconcile,
    deployment-store fallback, …) share one definition of "data key". See
    :func:`list_data_objects` when per-object size / etag / sidecar presence is
    also needed.

    Unlike :func:`list_keys`, this does not expose a ``suffix`` filter: the sole
    narrowing here is the sidecar exclusion. That omission is intentional — no
    call site needs an additional suffix filter, so callers hand-filter the
    returned list on the rare occasion they want one.

    Args:
        prefix: Key prefix to list under (see :func:`list_keys`).
        store: Object store, or ``None`` to resolve from infrastructure context.
        normalize: When ``True`` (default), normalise *prefix* before use.

    Returns:
        Sorted list of data object keys with sidecars removed.
    """
    return [
        k
        for k in await list_keys(prefix, store=store, normalize=normalize)
        if not is_sidecar_key(k)
    ]


# keyword_only_after goes outside @deprecated; see upload_file_from_bytes.
@keyword_only_after("prefix")
@deprecated(
    "application_sdk.storage.list_data_keys_with_meta is deprecated; use "
    "application_sdk.storage.list_data_objects, which returns a DataObject "
    "(key, size, etag, has_sidecar) per data object — will be removed in v4.0.0.",
    stacklevel=2,
)
async def list_data_keys_with_meta(
    prefix: str = "",
    store: BoundStore | ObjectStore | None = None,
    *,
    normalize: bool = True,
) -> list[_LegacyListedObject]:
    """Like :func:`list_data_keys`, but return an :class:`ObjectMeta` per key.

    .. deprecated:: 3.63
        Use :func:`list_data_objects`: its :class:`DataObject` is an
        :class:`ObjectMeta` plus ``has_sidecar``. Will be removed in v4.0.0.

    Returns:
        Sorted list of :class:`ObjectMeta` for data objects only.
    """
    return [
        _LegacyListedObject(key=obj.key, size=obj.size, etag=obj.etag)
        for obj in await list_data_objects(prefix, store=store, normalize=normalize)
    ]


@keyword_only_after("prefix")
async def delete_prefix(
    prefix: str,
    store: ObjectStore | None = None,
    *,
    normalize: bool = True,
) -> int:
    """Delete all objects whose key starts with *prefix*.

    Uses the store's native bulk-delete API where available (S3 batches up to
    1 000 keys per request; Azure up to 256; GCS issues 10 parallel individual
    DELETE requests).  A not-found error after the fresh listing means a key
    vanished between the two calls — the desired end state for that key is
    reached either way, so it is benign: it is logged as a warning (it can
    indicate two apps sharing the prefix) and the delete falls back to an
    idempotent per-key pass (FND-341).  Every other error is fatal.

    Args:
        prefix: Key prefix — all objects under this prefix are deleted.
            Normalised by default (see :func:`normalize_key`).  ``"a/b"`` also
            deletes an object stored at ``a/b`` itself; ``"a/b/"`` deletes that
            object only when it is a zero-byte directory marker.
        store: An obstore-compatible store instance, or ``None`` to use the
            store from the current infrastructure context.
        normalize: When ``True`` (default), normalise *prefix* before use.

    Returns:
        Number of objects deleted.  Keys that vanished concurrently are not
        counted — only objects this call actually removed.

    Raises:
        StorageRootKeyError: *prefix* names the store root — ``""``, ``"."``,
            ``"/"`` or the staging root (``./local/tmp``) itself; with
            ``normalize=False``, ``""`` or only ``/``.  As a prefix that is
            every object in the bucket, every app's data, so the call is
            refused before any store is resolved or listed.  Shared guard:
            :func:`~application_sdk._storage_keys.require_non_root_key`.
        StorageError: If the listing fails, or if a deletion fails for any
            reason other than the key already being gone.
        ObjectStoreNotProvidedError: If *store* is ``None`` and no infrastructure store is set.
    """
    # Refuse the store root before anything else: an empty normalised prefix
    # lists, and so deletes, every object in the bucket (FND-6121).
    require_non_root_key(prefix, field="prefix", normalize=normalize)
    resolved = _resolve_store(store)
    names_directory = prefix.endswith("/")
    prefix = _normalize_listing_prefix(prefix, normalize)

    # include_markers=True so intermediate zero-byte "folder" objects within
    # the requested prefix (e.g. "artifacts/run/sub" when deleting "artifacts/")
    # are deleted alongside real files.  Note: the marker *at* the prefix root
    # (e.g. "artifacts/run" when prefix = "artifacts/run/") sits outside the
    # prefix-filtered listing due to trailing-slash normalisation and is handled
    # separately below via a best-effort delete of the bare root key.
    try:
        items = await _list_items(resolved, prefix or None, include_markers=True)
    # conformance: ignore[E004] always re-raises as StorageError; no logging needed at this layer
    except Exception as exc:
        raise _storage_error_for(
            exc, prefix, f"Failed to list keys with prefix '{prefix}'", resolved
        ) from exc

    paths = [path for path, _, _ in items]

    # Also delete the directory marker at the prefix root itself (e.g. the GCS
    # object "artifacts/run" when prefix = "artifacts/run/").  obstore strips
    # trailing slashes from all keys, so the marker for the requested directory
    # never starts with the slash-terminated prefix and is not returned by the
    # listing above.  Probe with HEAD first (rather than DELETE-and-swallow)
    # because some backends (MemoryStore, S3) silently succeed on deleting a
    # non-existent key, which would inflate the count.
    root_marker = prefix.rstrip("/")
    if root_marker and root_marker not in paths:
        try:
            root = await obstore.head_async(resolved, root_marker)
            if not names_directory or root["size"] == 0:
                paths.append(root_marker)
        # conformance: ignore[E004] probe for directory marker existence; not-found is expected and swallowed intentionally
        except Exception as exc:
            # A local store maps the bare marker key onto the directory the
            # prefix holds, and its stat does not surface as "not found" (on
            # Windows it is a GenericError "Access is denied") — that is a
            # directory collision (no marker object), not a permission error.
            # The store and key are threaded in so the relaxation is decided by
            # what the key actually resolves to, not by the message wording.
            if not (
                _is_not_found(exc)
                or _is_local_dir_collision(exc, resolved, root_marker)
            ):
                raise _storage_error_for(
                    exc,
                    root_marker,
                    f"Failed to check root marker '{root_marker}'",
                    resolved,
                ) from exc
            # not-found → no marker exists, nothing to add

    if not paths:
        return 0

    try:
        await obstore.delete_async(resolved, paths)
    # conformance: ignore[E004] not-found is the benign list/delete race handled below (logged + retried per key); every other error re-raises as StorageError
    except Exception as exc:
        if not _is_not_found(exc):
            raise _storage_error_for(
                exc,
                prefix,
                f"Failed to delete {len(paths)} objects with prefix '{prefix}'",
                resolved,
            ) from exc

        # A key vanished between the listing and the bulk delete (GCS and Azure
        # report a per-key not-found; S3 and MemoryStore treat it as success).
        # The end state this call wants — the object gone — is already true for
        # that key, so failing the caller over it turns a benign race into a
        # workflow failure (FND-341).  It *can* mean two apps are writing the
        # same prefix, which is worth seeing, so say so at WARNING instead.
        logger.warning(
            "Object under prefix '%s' vanished between listing and bulk delete; "
            "retrying %d key(s) individually. This is benign on its own, but can "
            "indicate two apps writing the same prefix. Store error: %s",
            prefix,
            len(paths),
            exc,
            exc_info=True,
        )
        # obstore's bulk delete is all-or-nothing to the caller: it names at most
        # one key and stops at the first per-key failure, so neither which keys
        # are gone nor which are still there is knowable from here.  Re-run the
        # deletes one key at a time — ``ops.delete`` is idempotent (``False`` on
        # not-found) and still fatal on real errors — so the prefix ends up empty
        # and the count reflects only what this call removed.
        return await _delete_paths_individually(resolved, paths)

    return len(paths)


async def _delete_paths_individually(
    store: ObjectStore,
    paths: list[str],
    *,
    max_concurrency: int = 10,
) -> int:
    """Delete *paths* one key at a time, skipping keys that are already gone.

    Fallback path for the benign list/delete race in :func:`delete_prefix`; the
    default concurrency matches obstore's own fan-out for stores without a
    native bulk delete.

    Returns:
        Number of keys that existed and were deleted.

    Raises:
        StorageError: If a delete fails for any reason other than not-found.
            The first failure also cancels the remaining per-key deletes and
            *waits* for that cancellation to finish before propagating, so no
            sibling delete outlives the raised error (see :func:`_run_bounded`).
    """
    deleted = await _run_bounded(
        [_delete_object(p, store=store, normalize=False) for p in paths],
        max_concurrency,
    )
    return sum(deleted)


def _local_relative_key(key: str, strip: str) -> str:
    """Return the path *key* should occupy under a download destination.

    With *strip* empty the key is used whole (full-store-path layout). Otherwise
    *strip* — the normalised listing prefix, without its trailing ``/`` — is
    removed, so the tree *under* the prefix is what lands locally.

    The strip is boundary-aware: only a key that *is* the prefix or sits under
    it (``<strip>/...``) is stripped. A bare ``startswith`` match would also
    mis-strip a sibling key sharing a string prefix (``a/b2/x`` under strip
    ``a/b`` → ``2/x``) — reachable when the caller passes ``normalize=False``
    with a slash-less prefix, where the listing itself is not boundary-safe.
    """
    if not strip or not (key == strip or key.startswith(strip + "/")):
        return key
    relative = key[len(strip) :].lstrip("/")
    # A key that *is* the prefix (only reachable with normalize=False and a
    # slash-less prefix) leaves nothing to join, which would target the
    # destination directory itself — keep its basename so a file is written.
    return relative or PurePosixPath(key).name


@keyword_only_after("prefix")
async def download_prefix(
    prefix: str,
    local_dir: str | Path,
    store: ObjectStore | None = None,
    *,
    suffix: str = "",
    normalize: bool = True,
    strip_prefix: bool = False,
    max_concurrency: int | None = None,
    sync: bool = False,
) -> list[str]:
    """Download all objects under *prefix* to a local directory.

    *strip_prefix* selects between the two layouts:

    * ``False`` (default) — each key's full store path is preserved under
      *local_dir* (key ``artifacts/run/file.json`` →
      ``local_dir/artifacts/run/file.json``).
    * ``True`` — *prefix* is stripped, so the tree beneath it is reproduced
      directly in *local_dir* (key ``artifacts/run/file.json`` under prefix
      ``artifacts/run`` → ``local_dir/file.json``).

    Pass ``strip_prefix=True`` whenever *local_dir* already names the same
    directory as *prefix* — otherwise the prefix appears twice in the result
    (``<out>/transformed/artifacts/.../transformed/table/``) and any reader that
    looks for a fixed subpath such as ``<out>/transformed/table`` finds nothing
    (FND-340). It is the exact inverse of
    :func:`upload_prefix` ``(local_dir, prefix)``, which writes each file's path
    *relative to* ``local_dir`` under ``prefix``.

    Downloads run concurrently (up to *max_concurrency* at a time). If one
    fails, or the caller is cancelled, the rest are cancelled and this waits
    for their in-flight file I/O to stop before propagating — nothing is still
    writing under *local_dir* once the error (or cancellation) reaches the
    caller, so a retry into the same directory cannot race a previous attempt.

    With *sync* the download mirrors the prefix instead of adding to
    *local_dir*: the tree the prefix maps to (``local_dir`` itself with
    *strip_prefix*, else ``local_dir/<prefix>``) ends up holding exactly the
    listed objects. An object whose local file already matches the listing's
    size and etag — as recorded by the previous sync in that tree's
    ``.sdk-sync/`` index — is not downloaded again; an object without an etag
    always is. Local files the listing does not name are deleted, once every
    download has succeeded; with *suffix*, only files carrying that suffix are
    candidates, since the listing says nothing about the rest.

    ``{key}.sha256`` sidecars are not mirrored to disk: they are SDK
    bookkeeping, and a caller that hands the downloaded directory to a reader
    which globs it (a RocksDB / DuckDB state directory, a parquet dataset) must
    not find extra files in it. They are instead consumed here — each object is
    verified against its sidecar as it lands (FND-306).

    Args:
        prefix: Object key prefix to download.
        local_dir: Local directory to write files into.
        store: Source store, or ``None`` to use the infrastructure store.
        suffix: Optional extension filter (e.g. ``".parquet"``).
        normalize: When ``True`` (default), normalise *prefix* before use.
        strip_prefix: When ``True``, drop *prefix* from each key so only the
            tree below it is written under *local_dir*.  Defaults to ``False``
            (full store path preserved).
        max_concurrency: Maximum parallel downloads. ``None`` (default) reads
            ``ATLAN_MAX_CONCURRENT_STORAGE_TRANSFERS`` at call time.
        sync: When ``True``, skip objects already current locally and delete
            local files the listing does not name (see above).  Defaults to
            ``False``.

    Returns:
        List of local file paths for every listed object.  With *sync* this
        includes the files skipped as already current — the list is the
        mirror's content, not only what crossed the wire.

    Raises:
        StorageError: If listing or downloading fails.
        StorageIntegrityError: If an object does not match its sidecar digest.
        ObjectStoreNotProvidedError: If *store* is ``None`` and no infrastructure store is set.
    """
    if max_concurrency is None:
        max_concurrency = _settings.max_concurrent_storage_transfers()
    objects = await list_data_objects(prefix, store=store, normalize=normalize)
    if suffix:
        lsuffix = suffix.lower()
        objects = [o for o in objects if o.key.lower().endswith(lsuffix)]
    return await _download_listed(
        objects,
        prefix,
        local_dir,
        store,
        suffix=suffix,
        normalize=normalize,
        strip_prefix=strip_prefix,
        max_concurrency=max_concurrency,
        sync=sync,
    )


async def _download_listed(
    objects: list[DataObject],
    prefix: str,
    local_dir: str | Path,
    store: ObjectStore | None,
    *,
    suffix: str,
    normalize: bool,
    strip_prefix: bool,
    max_concurrency: int,
    sync: bool,
    unwrap_lone_failure: bool = False,
) -> list[str]:
    """Download an already-listed set of *objects* under *prefix*.

    The body of :func:`download_prefix` after its listing, split out for a
    caller that must download a *chosen subset* of a prefix — the keys a
    current-state manifest names, not every key a failed commit left beside
    them — with the same layout, integrity and *sync* semantics. With *sync*
    the subset is the mirror: local files outside it are pruned.

    ``CloudStore`` is the other caller: it lists a customer bucket itself (its
    listing keeps ``.sha256`` keys, which are customer data there) and passes
    every object with ``has_sidecar=False``. *unwrap_lone_failure* is passed
    to :func:`_run_bounded` for it.
    """
    local = Path(local_dir)
    # Strip against the *normalised* listing prefix rather than the caller's raw
    # argument: normalisation is what the listing matched on, so a v2-style
    # "./local/tmp/artifacts/..." prefix strips exactly like its "artifacts/..."
    # key form.
    strip = (
        _normalize_listing_prefix(prefix, normalize).rstrip("/") if strip_prefix else ""
    )
    # Reject keys whose resolved path escapes local_dir (e.g. via ".." segments).
    destinations = [
        str(_safe_join_under(local, _local_relative_key(obj.key, strip)))
        for obj in objects
    ]

    todo = list(zip(objects, destinations, strict=True))
    if sync:
        # The tree this prefix maps to locally — and so the only tree a sync
        # may prune: a sibling prefix downloaded into the same local_dir is
        # not this listing's business.
        sync_root = _safe_join_under(
            local,
            "" if strip_prefix else _normalize_listing_prefix(prefix, normalize),
        )
        _reject_internal_keys(sync_root, destinations)
        # Every offload of a sync is drained on unwind, not only the fan-out's:
        # a cancelled index write or prune whose thread ran on could rewrite the
        # index, or unlink a file, after a retry had already downloaded it.
        index = await _run_drained(run_in_thread(_read_sync_index, sync_root))
        todo, current = await _run_drained(
            run_in_thread(_plan_sync, sync_root, todo, index)
        )
        # Drop the entries about to be re-downloaded *before* downloading: a
        # failed run must never leave the index vouching for an etag the file
        # on disk may no longer hold.
        if current != index:
            await _run_drained(run_in_thread(_write_sync_index, sync_root, current))

    async def _download_one(obj: DataObject, dest: str) -> None:
        # Pass the listing's size + etag so a large object is fetched via
        # bounded parallel range GETs (each with its own timeout / retry
        # budget, version-pinned via If-Match) while small objects still
        # stream in a single GET — and no per-file HEAD is issued, since
        # the metadata is already known. (BLDX-1513 / BLDX-1523)
        # has_sidecar comes from the same listing, so verification costs at
        # most the one GET that actually reads the digest.
        await download_file_chunked(
            obj.key,
            local_path=dest,
            store=store,
            normalize=False,
            file_size=obj.size,
            etag=obj.etag,
            sidecar_present=obj.has_sidecar,
        )

    # Generator: the bounded pool pulls lazily, so a 100k-object prefix holds
    # max_concurrency coroutines, not one per object (FND-4082).
    await _run_bounded(
        (_download_one(obj, d) for obj, d in todo),
        max_concurrency,
        unwrap_lone_failure=unwrap_lone_failure,
    )

    if sync:
        await _run_drained(
            run_in_thread(
                _write_downloaded_index,
                sync_root,
                list(zip(objects, destinations, strict=True)),
            )
        )
        await _run_drained(
            run_in_thread(_prune_unlisted, sync_root, set(destinations), suffix)
        )
    return destinations


#: The index a ``download_prefix(..., sync=True)`` keeps inside
#: :data:`~application_sdk.common._listing.SYNC_INDEX_DIRNAME` of the tree it
#: mirrors: relative POSIX path -> the ``(size, etag)`` that file was
#: downloaded at, and the ``mtime_ns`` it had on disk right after.
#:
#: JSON Lines -- a version header, then one object per line -- so a large
#: mirror is read a line at a time into the one mapping the plan needs, rather
#: than as the whole text plus a decoded copy of it (version 1 was a single
#: JSON document, and is read as empty: one full re-download, then version 2).
_SYNC_INDEX_FILENAME = "index.jsonl"
_SYNC_INDEX_VERSION = 2


@dataclass(frozen=True)
class _SyncEntry:
    """What the index recorded for one mirrored file."""

    size: int
    etag: str
    mtime_ns: int


_SyncIndex = dict[str, _SyncEntry]


def _sync_index_path(root: Path) -> Path:
    return root / SYNC_INDEX_DIRNAME / _SYNC_INDEX_FILENAME


def _read_sync_index(root: Path) -> _SyncIndex:
    """Load the sync index under *root*; empty when absent or unreadable.

    An unreadable index only costs a full re-download, never a wrong skip, so
    it is reported and treated as empty rather than failing the download. A
    malformed line drops only that line's entry, for the same reason.
    """
    path = _sync_index_path(root)
    index: _SyncIndex = {}
    try:
        with path.open(encoding="utf-8") as fh:
            header = msgspec.json.decode(fh.readline() or "null")
            if (
                not isinstance(header, dict)
                or header.get("version") != _SYNC_INDEX_VERSION
            ):
                return {}
            for line in fh:
                row = msgspec.json.decode(line)
                if (
                    isinstance(row, dict)
                    and isinstance(row.get("path"), str)
                    and isinstance(row.get("size"), int)
                    and isinstance(row.get("etag"), str)
                    and isinstance(row.get("mtime_ns"), int)
                ):
                    index[row["path"]] = _SyncEntry(
                        row["size"], row["etag"], row["mtime_ns"]
                    )
    except FileNotFoundError:
        return {}
    # conformance: ignore[E002] a corrupt index degrades to a full re-download; logged
    except (OSError, ValueError) as exc:
        logger.warning(
            "Ignoring unreadable sync index %s; every object will be downloaded: %s",
            path,
            exc,
            exc_info=True,
        )
        return {}
    return index


def _write_sync_index(root: Path, index: _SyncIndex) -> None:
    with atomic_write(
        _sync_index_path(root), operation="write sync index", mode="w", encoding="utf-8"
    ) as fh:
        fh.write(msgspec.json.encode({"version": _SYNC_INDEX_VERSION}).decode() + "\n")
        for rel in sorted(index):
            entry = index[rel]
            row = {
                "path": rel,
                "size": entry.size,
                "etag": entry.etag,
                "mtime_ns": entry.mtime_ns,
            }
            fh.write(msgspec.json.encode(row).decode() + "\n")


def _write_downloaded_index(root: Path, pairs: list[tuple[DataObject, str]]) -> None:
    """Record every file just downloaded, with the mtime it now has on disk."""
    _write_sync_index(root, _index_entries(root, pairs))


def _sync_relpath(root: Path, dest: str) -> str | None:
    """*dest* relative to *root* as an index key, or ``None`` if outside it."""
    try:
        return Path(dest).relative_to(root).as_posix()
    except ValueError:
        return None


def _reject_internal_keys(root: Path, destinations: list[str]) -> None:
    """Refuse a sync whose listing maps an object into an SDK working directory.

    The sync index lives at ``SYNC_INDEX_DIRNAME`` inside the mirrored tree, so
    an object keyed there would be overwritten by the index write, and every
    walker skips those directories, so it would then vanish from uploads and
    reads too. Silently skipping it would be the same loss, so the sync fails.
    """
    for dest in destinations:
        rel = _sync_relpath(root, dest)
        if rel is not None and has_internal_component(rel):
            raise StorageConfigError(
                "download_prefix(sync=True) cannot mirror an object into an SDK "
                "working directory; its key collides with the sync's own files.",
                key=rel,
            )


def _index_entries(root: Path, pairs: Iterable[tuple[DataObject, str]]) -> _SyncIndex:
    """Index entries for downloaded *pairs*; objects without an etag get none."""
    index: _SyncIndex = {}
    for obj, dest in pairs:
        rel = _sync_relpath(root, dest)
        on_disk = _regular_file_stat(dest)
        if rel is not None and obj.etag is not None and on_disk is not None:
            size, mtime_ns = on_disk
            index[rel] = _SyncEntry(size, obj.etag, mtime_ns)
    return index


def _plan_sync(
    root: Path,
    pairs: list[tuple[DataObject, str]],
    index: _SyncIndex,
) -> tuple[list[tuple[DataObject, str]], _SyncIndex]:
    """Split *pairs* into those still to download and the index entries kept.

    An object is current only when the listing's etag and size match what the
    index recorded *and* the file on disk still has the size and ``mtime_ns``
    it had right after that download. The mtime is what catches a same-size
    local replacement without re-reading content; a replacement that also
    restores the original mtime (``cp -p``, ``touch -r``) is not caught.
    """
    todo: list[tuple[DataObject, str]] = []
    current: _SyncIndex = {}
    for obj, dest in pairs:
        rel = _sync_relpath(root, dest)
        recorded = index.get(rel) if rel is not None else None
        if (
            rel is not None
            and recorded is not None
            and obj.etag is not None
            and (recorded.size, recorded.etag) == (obj.size, obj.etag)
            and _regular_file_stat(dest) == (recorded.size, recorded.mtime_ns)
        ):
            current[rel] = recorded
        else:
            todo.append((obj, dest))
    return todo, current


def _regular_file_stat(path: str) -> tuple[int, int] | None:
    """``(size, mtime_ns)`` of a regular file at *path*, ``None`` otherwise."""
    try:
        st = os.stat(path, follow_symlinks=False)
    except FileNotFoundError:
        return None
    return (st.st_size, st.st_mtime_ns) if stat.S_ISREG(st.st_mode) else None


def _prune_unlisted(root: Path, keep: set[str], suffix: str) -> None:
    """Delete files under *root* not in *keep*, skipping SDK working dirs.

    With *suffix*, only files carrying it are candidates: a suffix-filtered
    listing says nothing about the others, so they are not "not listed".
    """
    lsuffix = suffix.lower()
    for dirpath, dirs, filenames in os.walk(root, followlinks=False):
        prune_internal_dirs(dirs)
        for fname in filenames:
            path = os.path.join(dirpath, fname)
            if path in keep or (lsuffix and not fname.lower().endswith(lsuffix)):
                continue
            logger.debug("Sync removing local file not in the listing: %s", path)
            os.unlink(path)


@keyword_only_after("local_dir")
async def upload_prefix(
    local_dir: str | Path,
    prefix: str,
    store: BoundStore | ObjectStore | None = None,
    *,
    normalize: bool = True,
    retain_local_copy: bool = True,
    max_concurrency: int | None = None,
    prune: bool = False,
) -> list[str]:
    """Upload all files under *local_dir* to the store under *prefix*.

    Each file's relative path is preserved under *prefix*. Uploads run
    concurrently; the first failure cancels the rest and waits for their
    in-flight work to stop before propagating.

    With *prune*, once every upload has succeeded, keys under *prefix* that
    this call did not upload are deleted — the prefix ends up holding exactly
    this directory. An uploaded key's ``.sha256`` sidecar is kept. A failed
    upload deletes nothing.
    Local ``.sha256`` markers are skipped so stale local digests cannot replace
    the integrity sidecars generated by the uploads.
    Symlinks are skipped to prevent path-traversal, and SDK working
    directories (:data:`~application_sdk.common._listing.INTERNAL_DIRNAMES`) are
    not descended into — an artifact still being staged by an atomic write must
    not be uploaded as though it were finished (FND-318).

    Note:
        Param order is ``(local_dir, prefix)`` — source first, destination second.
        This is the inverse of :func:`download_prefix` ``(prefix, local_dir)`` which
        also follows source-first convention. The *layout* round-trips only with
        ``download_prefix(..., strip_prefix=True)``; the default download keeps
        each key's full store path, which nests the prefix under *local_dir*.

    Args:
        local_dir: Local directory to upload from.
        prefix: Destination key prefix in the store.
        store: Target store, or ``None`` to use the infrastructure store.
        normalize: When ``True`` (default), normalise *prefix* before use.
        retain_local_copy: When ``True`` (default), keep local files.
        max_concurrency: Maximum parallel uploads. ``None`` (default) reads
            ``ATLAN_MAX_CONCURRENT_STORAGE_TRANSFERS`` at call time.
        prune: When ``True``, delete keys under *prefix* not uploaded by this
            call.  Defaults to ``False``.

    Returns:
        List of uploaded object keys.

    Raises:
        StorageConfigError: If *prune* is set with an empty *prefix* — that
            would prune the whole store.
        StorageError: If an upload, or with *prune* the listing or a delete,
            fails.
    """
    if max_concurrency is None:
        max_concurrency = _settings.max_concurrent_storage_transfers()
    local = Path(local_dir)
    if normalize and prefix:
        prefix = normalize_key(prefix)
    if prune and not prefix.strip("/"):
        raise StorageConfigError(
            "upload_prefix(prune=True) needs a non-empty prefix; an empty one "
            "would delete every key in the store that this call did not upload."
        )

    async def _upload_one(key: str, path: Path) -> object:
        return await upload_file(
            key,
            local_path=path,
            store=store,
            normalize=False,
            retain_local_copy=retain_local_copy,
        )

    uploaded = await _upload_tree(
        local, prefix, _upload_one, max_concurrency=max_concurrency
    )

    if prune:
        keep = set(uploaded) | {sidecar_key(k) for k in uploaded}
        # Slash-terminated so the listing cannot bleed into a sibling prefix
        # ("out" must not match "out_backup/...").
        existing = await list_keys(
            prefix.rstrip("/") + "/", store=store, normalize=False, include_markers=True
        )
        stale = [k for k in existing if k not in keep]
        if stale:
            await _delete_paths_individually(_resolve_store(store), stale)
    return uploaded


async def _upload_tree(
    local: Path,
    prefix: str,
    upload_one: Callable[[str, Path], Awaitable[object]],
    *,
    max_concurrency: int = 4,
    sidecars: bool = True,
    unwrap_lone_failure: bool = False,
) -> list[str]:
    """Upload every regular file under *local* to *prefix*, key used as given.

    The engine under :func:`upload_prefix` and ``CloudStore.upload_dir``: the
    walk and the bounded fan-out. Each file goes through *upload_one(key,
    path)*, so a caller keeps its own per-file contract — ``CloudStore`` maps a
    401/403 and wraps a local read failure in a keyed ``StorageError`` per
    file, before a sibling's failure can group with it. Symlinks are skipped
    and SDK working directories are not descended into.

    *sidecars* says whether the uploads take part in the SDK integrity
    protocol. When ``True`` local ``.sha256`` files are skipped, so a stale
    local digest cannot replace the sidecar the upload writes. A customer
    bucket (``CloudStore``) passes ``False``: a local ``.sha256`` file is
    ordinary data that uploads like any other. *unwrap_lone_failure* is passed
    to :func:`_run_bounded`.
    """

    def _collect_files() -> list[tuple[str, Path]]:
        collected: list[tuple[str, Path]] = []
        for root, dirs, filenames in os.walk(local, followlinks=False):
            prune_internal_dirs(dirs)
            for fname in filenames:
                file_path = Path(root) / fname
                if file_path.is_symlink():
                    continue
                # Local integrity markers must not overwrite store-side digests.
                if sidecars and is_sidecar_key(fname):
                    continue
                rel = file_path.relative_to(local)
                # Use PurePosixPath to ensure forward slashes in S3 keys (Windows uses backslash)
                rel_posix = PurePosixPath(*rel.parts)
                key = f"{prefix}/{rel_posix}" if prefix else str(rel_posix)
                collected.append((key, file_path))
        return collected

    # Offloaded: the walk is one stat per entry over a whole run's output
    # directory, which on a large extraction is thousands of syscalls with no
    # await between them. Inline it holds the event loop — and the enclosing
    # activity's auto-heartbeat — for the entire traversal (ADR-0010).
    files: list[tuple[str, Path]] = await run_in_thread(_collect_files)

    async def _one(key: str, path: Path) -> str:
        await upload_one(key, path)
        return key

    # Generator: the bounded pool pulls lazily, so a large tree does not build
    # every coroutine up front.
    return await _run_bounded(
        (_one(k, p) for k, p in files),
        max_concurrency,
        unwrap_lone_failure=unwrap_lone_failure,
    )


# keyword_only_after goes outside @deprecated: its warning counts exactly one
# wrapper frame (its own), and stacklevel=2 makes @deprecated's warning skip it.
# Either other arrangement points one of the two warnings into a wrapper.
@keyword_only_after("content")
@deprecated(
    "application_sdk.storage.batch.upload_file_from_bytes is deprecated; use "
    "application_sdk.storage.upload_bytes, which writes the bytes directly "
    "instead of staging them through a temp file — will be removed in v4.0.0.",
    stacklevel=2,
)
async def upload_file_from_bytes(
    key: str,
    content: bytes,
    store: ObjectStore | None = None,
    *,
    normalize: bool = True,
) -> str:
    """Upload bytes directly to *key* in the store.

    .. deprecated:: 3.60
        Use :func:`application_sdk.storage.upload_bytes`. Will be removed in
        v4.0.0.

    Args:
        key: Destination object key.
        content: Bytes to upload.
        store: Target store, or ``None`` to use the infrastructure store.
        normalize: When ``True`` (default), normalise *key* before use.

    Returns:
        Hex-encoded SHA-256 digest of the uploaded content.
    """
    sha256 = await upload_bytes(key, content, store=store, normalize=normalize)
    # compute_hash defaults to True, so upload_bytes always returns the digest.
    assert sha256 is not None
    return sha256
