"""Transparent FileReference persist / materialise for Temporal activities.

These helpers are called automatically by ``create_activity_from_task()``
to handle large-payload cross-task data transfer:

* Before a task runs, ``materialize_file_refs`` downloads any durable
  ``FileReference`` fields in the input to local temp files.
* After a task completes, ``persist_file_refs`` uploads any ephemeral
  ``FileReference`` fields in the output to the store and marks them
  durable.

This makes ``FileReference`` round-trips transparent to task authors.

SHA-256 sidecar verification
-----------------------------
After every persist, a ``{storage_path}.sha256`` sidecar is written to the
store and a ``{local_path}.sha256`` sidecar is written locally.  Before a
re-use of an already-materialised file (``local_path`` is set), the local
sidecar is checked:

* **Missing sidecar** — conservative default: assume the file must be
  re-verified.  ``materialize_file_reference`` will fetch the stored sidecar
  and, if the hashes agree, simply stamp the local sidecar without re-downloading.
* **Stat fingerprint matches** — the sidecar records the file's
  ``(size, mtime_ns, inode)`` next to its digest; while they still match, the
  file is reused without being read (FND-4081). This is the same-pod hand-off,
  and a multi-GB re-hash here used to hold the event loop for seconds.
* **Stat moved, or a digest-only sidecar** — the file is re-hashed in a worker
  thread. A match re-stamps the sidecar; a mismatch means the file is corrupt
  or partially written, so it is re-downloaded.

This ensures that:

1. A Temporal retry on a different worker (stale ``local_path``) always
   triggers a fresh download.
2. A crash mid-download (partial file, no sidecar) is detected and recovered.
3. Once a sidecar exists and matches, re-downloads are skipped entirely.
4. Concurrent activities sharing one durable ref (``local_path`` is a
   deterministic function of run, stage and entity) are safe: downloads
   stream into a temp file and land via ``os.replace``, and the
   materialise-and-verify step holds a per-path lock, so a second activity
   waits and reuses the file instead of re-downloading underneath the first
   (CONNECT-1126).
"""

from __future__ import annotations

import asyncio
import copy
import os
from collections import deque
from collections.abc import Callable, Coroutine, Iterator
from dataclasses import dataclass, fields, is_dataclass
from enum import Enum
from typing import TYPE_CHECKING, Any, TypeVar, overload

from pydantic import BaseModel

from application_sdk._runtime.offload import run_in_thread
from application_sdk._runtime.progress import current_progress_tracker
from application_sdk.contracts.types import (
    FileReference,
    Lazy,
    StorageTier,
    StoreTarget,
)
from application_sdk.observability.logger_adaptor import get_logger
from application_sdk.storage._concurrency import _run_bounded
from application_sdk.storage._local_marker import (
    file_fingerprint,
    hash_fingerprinted,
    read_local_marker,
    trusted_digest,
)
from application_sdk.storage._positional import keyword_only_after
from application_sdk.storage.errors import StorageConfigError
from application_sdk.storage.reference import (
    _materialize_dedup_key,
    _persist_target,
    _write_local_sidecar,
)

if TYPE_CHECKING:
    from obstore.store import ObjectStore

__all__ = [
    "has_refs_to_materialize",
    "has_refs_to_persist",
    "iter_named_file_refs",
    "materialize_file_refs",
    "NamedFileRef",
    "persist_file_refs",
]


logger = get_logger(__name__)

#: A model a persist/materialize pass returns as the same class: a changed
#: model is rebuilt with ``model_copy``, which keeps ``type(node)``. Containers
#: are not covered: a list/tuple/dict subclass (a NamedTuple, say) comes back
#: as the built-in, so only the model case promises the input's type.
_ModelT = TypeVar("_ModelT", bound=BaseModel)


@dataclass(frozen=True)
class NamedFileRef:
    """One ``FileReference`` found in a contract tree, with where it was found.

    The *where* is what artifact validation needs and the bare ref cannot
    supply. Declarations are keyed by ``(entrypoint, contract field name)``, and
    whether a hand-off sits on an app's public boundary is a fact about the class
    that owns the field — neither is recoverable from a ``FileReference``, which
    carries only paths.
    """

    ref: FileReference
    """The reference itself."""

    field: str = ""
    """Name of the contract field it was reached through, or "" for a bare ref
    handed in at the top level."""

    owner: type | None = None
    """The model class declaring :attr:`field`, or ``None`` for a bare ref.

    For a ref inside a container (``list[FileReference]``,
    ``dict[str, FileReference]``) this is the model declaring the *container*
    field, so every element shares the one declaration keyed by that field name —
    which is how the declaration is keyed.
    """


#: Decides whether the walk descends into field *name* of *parent* (a model or
#: dataclass instance), whose value is *value*. ``False`` leaves the whole
#: subtree alone: not yielded, not rebuilt.
_FieldFilter = Callable[[object, str, object], bool]


#: Marks a dataclass field that has no value yet (``init=False``, no default).
_UNSET = object()


def _named_children(node: object) -> list[tuple[str, object]] | None:
    """The named children of a model or dataclass instance, or ``None``.

    A model contributes its declared fields, then its extras (an
    ``extra="allow"`` contract carrying app state): a ref riding there is as
    much a hand-off as one in a typed field. A dataclass contributes every
    field, ``init=False`` ones included, since a ref there is carried too;
    an ``init=False`` field with no default that has not been assigned yet
    holds nothing, so it is skipped rather than raising ``AttributeError``.
    """
    if isinstance(node, BaseModel):
        children = [(name, getattr(node, name)) for name in type(node).model_fields]
        children.extend((node.model_extra or {}).items())
        return children
    if is_dataclass(node) and not isinstance(node, type):
        present = ((f.name, getattr(node, f.name, _UNSET)) for f in fields(node))
        return [(name, value) for name, value in present if value is not _UNSET]
    return None


#: The collections a contract may carry refs in: everything payload safety
#: admits with ``MaxItems`` (``Sequence`` / ``Set`` / ``Mapping`` validate to
#: one of these). ``dict`` is walked by value, separately.
_SEQUENCES = (list, tuple, set, frozenset, deque)


def _rebuild_named(node: object, changes: dict[str, object]) -> object:
    """Copy of model or dataclass *node* with *changes* applied, unvalidated.

    A dataclass is shallow-copied and its fields set past ``frozen``, rather
    than rebuilt through ``__init__`` / ``dataclasses.replace``: that would
    re-run ``__post_init__`` and refuse ``init=False`` fields, and a model's
    ``model_copy`` does not re-validate either.
    """
    if isinstance(node, BaseModel):
        return node.model_copy(update=changes)
    clone = copy.copy(node)
    for name, value in changes.items():
        object.__setattr__(clone, name, value)
    return clone


def _rebuild_sequence(node: object, items: list[object]) -> object:
    """*items* in the collection type of *node*.

    A ``NamedTuple`` keeps its class; any other subclass of a built-in comes
    back as the built-in.
    """
    if isinstance(node, list):
        return items
    if isinstance(node, tuple):
        make = getattr(type(node), "_make", None)
        return make(items) if make is not None else tuple(items)
    if isinstance(node, deque):
        return deque(items, maxlen=node.maxlen)
    if isinstance(node, frozenset):
        return frozenset(items)
    return set(items)


def _walk_file_refs(
    data: object,
    *,
    descend: _FieldFilter | None = None,
    field: str = "",
    owner: type | None = None,
) -> Iterator[NamedFileRef]:
    """Yield every ``FileReference`` in *data*, with the field it was reached by.

    The one definition of where a ref can sit in a contract tree; every walk
    in the SDK is this one or :func:`_map_file_refs`, which descends the same
    shapes. Containers pass the enclosing ``(owner, field)`` down unchanged; a
    model or dataclass re-keys to its own fields, so a ref on an inner model
    reports that inner model as its owner.

    Args:
        data: Model, dataclass, container or scalar to walk.
        descend: Field filter; ``None`` descends into every field.
        field: Field name the recursion arrived through.
        owner: Class declaring ``field``.
    """
    if isinstance(data, FileReference):
        yield NamedFileRef(ref=data, field=field, owner=owner)
        return
    named = _named_children(data)
    if named is not None:
        for name, value in named:
            if descend is None or descend(data, name, value):
                yield from _walk_file_refs(
                    value, descend=descend, field=name, owner=type(data)
                )
    elif isinstance(data, _SEQUENCES):
        for item in data:
            yield from _walk_file_refs(item, descend=descend, field=field, owner=owner)
    elif isinstance(data, dict):
        for value in data.values():
            yield from _walk_file_refs(value, descend=descend, field=field, owner=owner)


def _map_file_refs(
    data: object,
    fn: Callable[[FileReference], object],
    *,
    descend: _FieldFilter | None = None,
    on_dict: Callable[[dict[Any, object]], dict[Any, object]] | None = None,
) -> object:
    """Rebuild *data* with every ``FileReference`` replaced by ``fn(ref)``.

    Descends exactly the shapes :func:`_walk_file_refs` does. Never mutates:
    a node none of whose descendants changed is returned as itself (so
    ``result is data`` means nothing changed), and a changed one is copied.

    Args:
        data: Model, dataclass, container or scalar to rebuild.
        fn: Replacement for one ref; return the ref itself to leave it.
        descend: Field filter; ``None`` descends into every field.
        on_dict: Called on each plain dict after its values are mapped, with
            the mapped copy, and returns the dict to use. Lets a caller treat
            a dict shaped like a dumped ``FileReference`` as one.
    """
    if isinstance(data, FileReference):
        return fn(data)

    def recurse(value: object) -> object:
        return _map_file_refs(value, fn, descend=descend, on_dict=on_dict)

    named = _named_children(data)
    if named is not None:
        changes: dict[str, object] = {}
        for name, old in named:
            if descend is not None and not descend(data, name, old):
                continue
            new = recurse(old)
            if new is not old:
                changes[name] = new
        return _rebuild_named(data, changes) if changes else data
    if isinstance(data, _SEQUENCES):
        old_items = list(data)
        items = [recurse(v) for v in old_items]
        if all(a is b for a, b in zip(items, old_items, strict=True)):
            return data
        return _rebuild_sequence(data, items)
    if isinstance(data, dict):
        return _map_dict(data, recurse, on_dict)
    return data


def _map_dict(
    data: dict[Any, object],
    recurse: Callable[[object], object],
    on_dict: Callable[[dict[Any, object]], dict[Any, object]] | None,
) -> dict[Any, object]:
    """The dict step of :func:`_map_file_refs`: map values, then *on_dict*."""
    mapped = {k: recurse(v) for k, v in data.items()}
    if on_dict is not None:
        mapped = on_dict(mapped)
    if mapped.keys() == data.keys() and all(mapped[k] is data[k] for k in data):
        return data
    return mapped


def iter_named_file_refs(
    data: object, *, field: str = "", owner: type | None = None
) -> Iterator[NamedFileRef]:
    """Walk a contract tree yielding every ``FileReference`` with its field name.

    The same traversal :func:`_find_file_refs` does — that function is written in
    terms of this one, so the two cannot drift into disagreeing about which refs
    a tree contains, and both are the walk persist and materialise run. It
    reaches model fields and extras, dataclass fields, and lists, tuples, sets,
    frozensets, deques and dict values. Containers pass the enclosing
    ``(owner, field)`` down unchanged; a nested model or dataclass re-keys to
    its own fields, so a ref on an inner model reports that inner model as its
    owner and is therefore never counted as a boundary hand-off.

    Args:
        data: Model, container or scalar to walk.
        field: Field name the recursion arrived through — internal.
        owner: Model class declaring ``field`` — internal.

    Yields:
        One :class:`NamedFileRef` per reference, in the tree's own field order.
    """
    return _walk_file_refs(data, field=field, owner=owner)


def _find_file_refs(data: object) -> list[FileReference]:
    """Every ``FileReference`` in a model / dataclass / container tree."""
    return [named.ref for named in _walk_file_refs(data)]


def _is_lazy_field(node: object, name: str) -> bool:
    """Whether declared field *name* of model *node* carries the ``Lazy`` marker."""
    if not isinstance(node, BaseModel):
        return False
    info = type(node).model_fields.get(name)
    return info is not None and any(isinstance(m, Lazy) for m in info.metadata)


def _materialize_descends(node: object, name: str, value: object) -> bool:
    """The materialise pass's field filter: skip a ``Lazy`` field's whole subtree.

    ``Lazy`` marks the field, not a value shape: a list, dict or nested model
    of refs under a ``Lazy`` field is left un-materialised just as a bare ref
    is (FND-6195). Before that, only a field whose value was itself a
    ``FileReference`` was skipped, so a ``Lazy`` list was downloaded in full.
    """
    return not _is_lazy_field(node, name)


class _LocalCopy(Enum):
    """What a stat says about a durable ref's local copy, without reading it."""

    CURRENT = "current"
    """Nothing to do: not a durable ref, or its marker's stat still matches."""
    STALE = "stale"
    """Must materialise: no local file, no marker, a directory, or the size
    disagrees with the ref's ``size_bytes``."""
    UNVERIFIED = "unverified"
    """A file and a marker exist but the marker cannot be trusted on stat —
    its fingerprint moved, or it predates fingerprints. Only a hash decides."""


def _local_copy(ref: FileReference) -> _LocalCopy:
    """Classify *ref*'s local copy from a stat and its marker. Never hashes.

    Conservative: any I/O error reads as ``STALE`` so the caller triggers a
    fresh materialise. Directories are always ``STALE`` — they go through the
    full materialise check (list + per-file markers).
    """
    if not ref.is_durable or ref.storage_path is None:
        return _LocalCopy.CURRENT
    if ref.local_path is None:
        return _LocalCopy.STALE
    try:
        if trusted_digest(ref.local_path, size_bytes=ref.size_bytes) is not None:
            return _LocalCopy.CURRENT
        current = file_fingerprint(ref.local_path)
        if current is not None:
            size = current[0]
        elif os.path.isfile(ref.local_path):
            # A symlink to a regular file: never trusted on stat, but its
            # target's size is still checked against the producer's record.
            size = os.path.getsize(ref.local_path)
        else:
            # Missing or a directory: only a full materialise can produce
            # something to hand the task.
            return _LocalCopy.STALE
        if ref.size_bytes is not None and size != ref.size_bytes:
            return _LocalCopy.STALE
        if read_local_marker(ref.local_path) is None:
            return _LocalCopy.STALE
        return _LocalCopy.UNVERIFIED
    except Exception:
        logger.warning("Local sidecar check failed", exc_info=True)
        return _LocalCopy.STALE


async def _rehash_matches_marker(local_path: str) -> bool:
    """Hash *local_path* off the event loop; True if it matches its marker.

    A match re-stamps the marker with the file's current stat, so the next
    hand-off on this pod trusts it without hashing — this is also how a
    digest-only marker from an older SDK gets upgraded.
    """
    try:
        marker = await run_in_thread(read_local_marker, local_path)
        if marker is None:
            return False
        hashed = await hash_fingerprinted(local_path)
    except Exception:
        logger.warning("sha256 verification failed for local sidecar", exc_info=True)
        return False
    # A file that changed while it was being hashed: the digest describes
    # bytes it may no longer hold, so it proves nothing.
    if not hashed.stable or hashed.value != marker.sha256:
        return False
    # A symlink re-stamps digest-only (fingerprint None) and is re-hashed
    # next time, as before FND-4081.
    await run_in_thread(
        _write_local_sidecar, local_path, hashed.value, hashed.fingerprint
    )
    return True


async def _needs_materialize(
    ref: FileReference, rehashes: dict[str, asyncio.Task[bool]] | None = None
) -> bool:
    """Return True if the durable ref needs to be downloaded (or re-verified).

    A durable ref needs materializing when any of the following is true:

    * ``local_path`` is ``None`` — file has never been downloaded.
    * ``local_path`` is set but the file no longer exists on disk
      (e.g. the activity retried on a different worker pod).
    * The local ``.sha256`` sidecar is missing — conservative default;
      ``materialize_file_reference`` will validate against the stored sidecar
      before deciding whether to skip the actual download.
    * The file's size differs from the ref's ``size_bytes``.
    * The sidecar's stat fingerprint no longer matches and the file's sha256,
      computed in a worker thread, does not match the sidecar either — the
      file is corrupt or was only partially written.

    Args:
        rehashes: Shared across the refs of one tree so refs naming the same
            ``local_path`` hash it once between them.
    """
    state = await run_in_thread(_local_copy, ref)
    if state is _LocalCopy.UNVERIFIED:
        path = ref.local_path
        assert path is not None  # UNVERIFIED implies a local file
        if rehashes is None:
            return not await _rehash_matches_marker(path)
        if path not in rehashes:
            rehashes[path] = asyncio.ensure_future(_rehash_matches_marker(path))
        return not await rehashes[path]
    return state is _LocalCopy.STALE


def has_refs_to_persist(data: object) -> bool:
    """Return True if *data* contains ephemeral FileReferences (local but not durable)."""
    return any(
        ref.local_path is not None and not ref.is_durable
        for ref in _find_file_refs(data)
    )


def has_refs_to_materialize(data: object) -> bool:
    """Return True if *data* may contain durable FileReferences to download.

    A cheap pre-check that only stats files and reads their markers, so it is
    safe on the event loop. Missing local file, stale ``local_path``
    (different worker), missing sidecar, or a size that disagrees with the
    ref's ``size_bytes`` all return True — and so does a local copy whose
    sidecar cannot be trusted on stat alone. ``materialize_file_refs`` hashes
    those in a worker thread and downloads only the ones that do not match.
    """
    return any(
        _local_copy(ref) is not _LocalCopy.CURRENT for ref in _find_file_refs(data)
    )


def _resolve_ref_store(
    ref: FileReference, store: ObjectStore, upstream_store: ObjectStore | None
) -> ObjectStore:
    """Return the store that holds *ref*'s bytes.

    ``UPSTREAM`` refs read *upstream_store*; with no upstream bound they fall
    back to *store*, mirroring ``App.download``'s own routing.

    The tag is trusted here because a payload from outside the run cannot
    carry it: the workflow boundary (``_validate_workflow_input``) and the
    ``@update`` relay in ``app/base.py`` demote ``UPSTREAM`` to ``DEPLOYMENT``
    on every ref they admit. Inside a run, only ``App.download`` /
    ``App.upload`` set it, and app code that builds a ref by hand is
    trusted code, like a hand-written ``storage_path``.
    """
    if ref.store is StoreTarget.UPSTREAM and upstream_store is not None:
        return upstream_store
    return store


def _materialize_key(ref: FileReference) -> str:
    """Dedup key for materialise: one download per (store, storage_path).

    The same key in two stores is two different objects, so the store is part
    of the key.
    """
    if ref.storage_path is None:
        return str(id(ref))
    # Canonical, so "/a/f.json" and "a/f.json" share one download (FND-6124).
    return f"{ref.store.value}:{_materialize_dedup_key(ref.storage_path)}"


def _field_label(named: NamedFileRef) -> str:
    """How an error names the field *named* was reached through."""
    if named.owner is None:
        return "a top-level FileReference" if not named.field else named.field
    return f"{named.owner.__name__}.{named.field}"


#: What one upload to a pinned key is made of: the file or directory read
#: (``realpath``, so two spellings of one path agree) and the tier the durable
#: ref carries. Two refs with an equal claim on one key share its upload.
_PinClaim = tuple[str, StorageTier]


class _PersistPlan:
    """Pass 1 of persist: which upload each ephemeral ref is part of.

    A ref with no pinned ``storage_path`` is its own upload, keyed by
    ``id(ref)``: persist generates a fresh key for it. Refs pinned to one key
    share a single upload when they persist the same local path at the same
    tier, and are refused when they do not (FND-6196). Before, each was
    uploaded concurrently to the one key: with bodies of equal size both
    reported success, the store held whichever finished last, and the next
    task read those bytes through the other ref; with different sizes the
    loser failed as an incomplete upload, which one depending on scheduling.
    """

    def __init__(self) -> None:
        self._keys: dict[int, str] = {}
        self._claims: dict[str, tuple[NamedFileRef, _PinClaim]] = {}

    def key_for(self, named: NamedFileRef) -> str:
        """Upload key for *named*'s ref; raises if its pin is already claimed.

        Raises:
            StorageConfigError: Another ref already pins the same key to a
                different local path or tier. Raised before any upload runs.
            StorageRootKeyError: The ref pins the store root.
        """
        ref = named.ref
        target = _persist_target(ref)
        if target is None:
            key = f"id:{id(ref)}"
        else:
            key = f"pin:{target}"
            assert ref.local_path is not None  # persist only plans local refs
            claim: _PinClaim = (os.path.realpath(ref.local_path), ref.tier)
            first, first_claim = self._claims.setdefault(key, (named, claim))
            if first_claim != claim:
                raise _pin_conflict(
                    target, first, named, same_path=first_claim[0] == claim[0]
                )
        self._keys[id(ref)] = key
        return key

    def key_of(self, ref: FileReference) -> str | None:
        """The key :meth:`key_for` gave *ref*, or ``None`` if it was not planned."""
        return self._keys.get(id(ref))


def _pin_conflict(
    target: str, first: NamedFileRef, second: NamedFileRef, *, same_path: bool
) -> StorageConfigError:
    """The error for two refs pinning *target* to different content."""
    what = "different tiers" if same_path else "different local files"
    return StorageConfigError(
        f"Two FileReferences in the task result pin storage_path '{target}' "
        f"with {what}: {_field_label(first)} and {_field_label(second)}. "
        "Both would be uploaded to the one key, and only one upload can "
        "survive there, so a later task would read the other's bytes. Give "
        "each its own storage_path, or leave storage_path unset so the SDK "
        "generates a unique key.",
        key=target,
    )


async def _discard_persisted(
    store: ObjectStore,
    persisted: list[tuple[FileReference, FileReference]],
    max_concurrency: int,
) -> None:
    """Best-effort delete what a failed persist pass's finished refs uploaded.

    Each pair is ``(ephemeral ref, durable ref persist returned)``. Only refs
    whose key the SDK generated are deleted: that key is a fresh UUID, so the
    objects under it are this attempt's alone, and no retry overwrites them.
    A pinned ``storage_path`` is left alone: a retry writes the same key
    again, and a ``PERSISTENT`` pin is shared across runs by design.

    Every failure is logged and swallowed, so the caller re-raises the
    persist failure itself, not a cleanup error.
    """
    from application_sdk.storage.batch import (  # noqa: PLC0415 — circular: storage/__init__.py loads sibling modules
        delete_prefix,
    )
    from application_sdk.storage.ops import (  # noqa: PLC0415 — circular: storage/__init__.py loads sibling modules
        delete,
    )

    async def _discard(path: str, manifest_path: str | None) -> None:
        try:
            if path.endswith("/"):
                await delete_prefix(path, store=store, normalize=False)
            else:
                await delete(path, store=store, normalize=False)
                await delete(f"{path}.sha256", store=store, normalize=False)
            if manifest_path is not None:
                await delete(manifest_path, store=store, normalize=False)
        except Exception:
            logger.warning(
                "Could not delete FileReference '%s', uploaded before a "
                "sibling ref's persist failed; its objects stay in the store, "
                "named by no task result",
                path,
                exc_info=True,
            )

    targets = [
        (durable.storage_path, durable.manifest_path)
        for source, durable in persisted
        # Falsy, not None: persist reads "" as no pin, as it does here.
        if not source.storage_path
        and durable.is_durable
        and durable.storage_path is not None
    ]
    if not targets:
        return
    logger.info(
        "Deleting %d FileReference(s) this attempt uploaded before a sibling "
        "ref's persist failed",
        len(targets),
    )
    await _run_bounded(
        (_discard(path, manifest) for path, manifest in targets),
        max_concurrency,
    )


async def _replace_refs(
    data: object,
    store: ObjectStore,
    mode: str,
    output_path: str | None = None,
    *,
    upstream_store: ObjectStore | None = None,
) -> object:
    """Replace FileReference instances in a data tree using concurrent execution.

    Uses a three-pass approach:

    - **Pass 1 (collect)**: walk the tree, bucket unique operations by
      ``storage_path`` (materialize) or upload target (persist).  Refs sharing
      the same ``storage_path`` are coalesced — only the first-encountered ref
      triggers an actual download. Whether a ref needs materialising is
      decided once here, off the event loop, and reused by pass 3. In persist
      mode a ref with no pin is its own upload; refs pinning one key share an
      upload when they name the same local path and tier, and the pass raises
      ``StorageConfigError`` before anything is uploaded when they do not
      (see ``_PersistPlan``).
    - **Pass 2 (execute)**: run all unique coroutines concurrently, at most
      ``MAX_CONCURRENT_STORAGE_TRANSFERS`` at a time. The first failure
      cancels the rest and waits for them, threads included, before it
      propagates (see ``_run_bounded``). In persist mode it then deletes,
      best effort, what the refs that finished first uploaded under keys the
      SDK generated, since no result will name them (see
      ``_discard_persisted``).
    - **Pass 3 (scatter)**: rebuild the tree synchronously through
      ``_map_file_refs`` (copies, never mutates), writing results from the
      dict.

    Passes 1 and 3 are the shared walk (``_walk_file_refs`` /
    ``_map_file_refs``), so a ref in any shape a contract can declare (model
    fields and extras, dataclasses, list, tuple, set, frozenset, deque, dict)
    is persisted or materialised, not only those under a model, list, tuple
    or dict (FND-6194).
      Subsequent refs sharing a ``storage_path`` adopt the winner's
      ``local_path`` and emit a ``file_ref.materialize.dedup_hit`` debug event.

    Args:
        data: Input model, dataclass, collection, or scalar.
        store: obstore store used for upload/download.
        mode: ``"persist"`` or ``"materialize"``.
        output_path: Run-scoped base prefix passed through to
            ``persist_file_reference`` for ``RETAINED``-tier refs.
        upstream_store: Store a ref with ``store=UPSTREAM`` materialises
            from. ``None`` falls back to *store*.

    Returns:
        A new object tree with replaced FileReference instances (original
        objects are never mutated).
    """
    from application_sdk.constants import (  # noqa: PLC0415 — circular: constants imported transitively across the SDK
        MAX_CONCURRENT_STORAGE_TRANSFERS,
    )
    from application_sdk.storage.reference import (  # noqa: PLC0415 — circular: storage/__init__.py loads sibling modules
        materialize_file_reference,
        persist_file_reference,
    )

    # ── Pass 1: collect unique operations ─────────────────────────────────────
    # materialize: dedup by storage_path — same remote file → one download.
    # persist:     dedup by target       — one pinned key → one upload; an
    #              unpinned ref is its own upload (_PersistPlan).
    _plan = _PersistPlan()
    _factories: dict[str, Callable[[], Coroutine[Any, Any, FileReference]]] = {}
    _winners: dict[str, FileReference] = {}
    # materialize: refs to check, in tree order. Whether each needs a download
    # is decided once, below, and read back by the scatter pass — the check
    # may hash a multi-GB file, so it must not run per pass (FND-4081).
    _candidates: list[FileReference] = []
    _needs: dict[int, bool] = {}

    def _descend(node: object, name: str, value: object) -> bool:
        if mode != "materialize":
            return True
        if _materialize_descends(node, name, value):
            return True
        for skipped in _walk_file_refs(value):
            # conformance: ignore[L018] storage_path is in _KNOWN_EXTRA_KEYS; _build_extra_dict promotes it to an indexed OTLP attribute — %-style would lose the promotion
            logger.debug(
                "file_ref.materialize.lazy_skipped",
                storage_path=skipped.ref.storage_path,
            )
        return False

    for named in _walk_file_refs(data, descend=_descend):
        node = named.ref
        if not node.auto_materialize:
            continue  # app owns the lifecycle for this ref — skip
        if mode == "persist" and node.local_path is not None and not node.is_durable:
            key = _plan.key_for(named)
            if key not in _factories:
                _factories[key] = lambda r=node: persist_file_reference(
                    store, r, output_path=output_path
                )
                _winners[key] = node
        elif mode == "materialize":
            _candidates.append(node)

    if _candidates:
        rehashes: dict[str, asyncio.Task[bool]] = {}
        unique = list({id(ref): ref for ref in _candidates}.values())
        try:
            verdicts = await _run_bounded(
                (_needs_materialize(ref, rehashes) for ref in unique),
                MAX_CONCURRENT_STORAGE_TRANSFERS,
                unwrap_lone_failure=True,
            )
        except BaseException:
            # A rehash is its own task, shared by the refs naming its path, so
            # the fan-out does not own it. Cancelling its waiters cancels it,
            # but it may not have unwound yet; wait, so none outlives the raise.
            # (Its thread is already drained: it was offloaded inside the
            # fan-out's tracking scope.)
            leftover = [t for t in rehashes.values() if not t.done()]
            for task in leftover:
                task.cancel()
            if leftover:
                await asyncio.wait(leftover)
            raise
        _needs = {id(ref): needs for ref, needs in zip(unique, verdicts, strict=True)}
        for node in _candidates:
            if not _needs[id(node)]:
                continue
            key = _materialize_key(node)
            if key not in _factories:
                _factories[key] = lambda r=node: materialize_file_reference(
                    _resolve_ref_store(r, store, upstream_store), r
                )
                _winners[key] = node

    if not _factories:
        return data  # nothing to do — skip the fan-out entirely

    # ── Pass 2: execute concurrently, bounded ─────────────────────────────────
    async def _run(
        key: str, factory: Callable[[], Coroutine[Any, Any, FileReference]]
    ) -> tuple[str, FileReference]:
        result = await factory()
        # One ref persisted or materialised is one unit of work (ADR-0018).
        # The per-file and per-part marks inside transfer/ops already keep a
        # single large ref visible; this coarser mark exists for the label,
        # which tells an operator the interceptor was moving typed I/O rather
        # than the app being mid-transfer on one file.
        current_progress_tracker().mark_progress(f"file_ref.{mode}")
        if mode == "persist":
            # Recorded with no await after the upload, so a sibling's failure
            # cannot cancel this task between the two.
            _persisted.append((_winners[key], result))
        return key, result

    # Not asyncio.gather: it leaves siblings running after the first failure,
    # still holding their path locks, transfer-budget bytes and threads, so
    # Temporal's retry on this worker queues behind them. The first failure
    # here cancels the rest and drains their threads before it propagates.
    _persisted: list[tuple[FileReference, FileReference]] = []
    try:
        pairs = await _run_bounded(
            (_run(k, f) for k, f in _factories.items()),
            MAX_CONCURRENT_STORAGE_TRANSFERS,
            unwrap_lone_failure=True,
        )
    except Exception:
        # The failed attempt returns no result, so nothing will ever name
        # what the finished siblings uploaded, and a retry uploads them again
        # under new keys (FND-5450).
        if _persisted:
            await _discard_persisted(
                store, _persisted, MAX_CONCURRENT_STORAGE_TRANSFERS
            )
        raise
    _results: dict[str, FileReference] = dict(pairs)

    # ── Pass 3: scatter results back through the tree ─────────────────────────
    def _scatter(node: FileReference) -> FileReference:
        if mode == "persist" and node.local_path is not None and not node.is_durable:
            planned = _plan.key_of(node)
            result = node if planned is None else _results.get(planned, node)
            # A ref sharing another's upload names the same file, maybe
            # spelled differently: it keeps its own local_path.
            if result is not node and result.local_path != node.local_path:
                result = result.model_copy(update={"local_path": node.local_path})
            return result
        if mode == "materialize" and _needs.get(id(node), False):
            key = _materialize_key(node)
            result = _results.get(key, node)
            if node is not _winners.get(key):
                # conformance: ignore[L018] storage_path/dedup_key/reused_local_path/local_path are in _KNOWN_EXTRA_KEYS; _build_extra_dict promotes them to indexed OTLP attributes — %-style would lose the promotion
                logger.debug(
                    "file_ref.materialize.dedup_hit",
                    storage_path=node.storage_path,
                    dedup_key=key,
                    reused_local_path=result.local_path,
                    local_path=node.local_path,
                )
            return result
        return node

    # The same field filter as pass 1, so a lazy field is left as the
    # original durable ref, but without its logging: pass 1 already logged
    # each skipped ref once.
    return _map_file_refs(
        data,
        _scatter,
        descend=_materialize_descends if mode == "materialize" else None,
    )


@overload
async def persist_file_refs(
    store: ObjectStore, data: FileReference, output_path: str | None = None
) -> FileReference: ...
@overload
async def persist_file_refs(
    store: ObjectStore, data: _ModelT, output_path: str | None = None
) -> _ModelT: ...
@overload
async def persist_file_refs(
    store: ObjectStore, data: object, output_path: str | None = None
) -> object: ...
@keyword_only_after("data")
async def persist_file_refs(
    store: ObjectStore, data: object, output_path: str | None = None
) -> object:
    """Upload all ephemeral FileReferences in *data* to the store.

    Args:
        store: Destination obstore store.
        data: Dataclass tree potentially containing ephemeral
            ``FileReference`` objects.
        output_path: Run-scoped base prefix (e.g.
            ``artifacts/apps/{app}/workflows/{wf_id}/{run_id}``).  Required
            for any ``RETAINED``-tier ``FileReference`` in *data*.

    Returns:
        New object tree with all ephemeral FileReferences replaced by
        durable ones (with sha256 sidecars written).
    """
    return await _replace_refs(data, store, "persist", output_path=output_path)


@overload
async def materialize_file_refs(
    store: ObjectStore,
    data: FileReference,
    *,
    upstream_store: ObjectStore | None = None,
) -> FileReference: ...
@overload
async def materialize_file_refs(
    store: ObjectStore, data: _ModelT, *, upstream_store: ObjectStore | None = None
) -> _ModelT: ...
@overload
async def materialize_file_refs(
    store: ObjectStore, data: object, *, upstream_store: ObjectStore | None = None
) -> object: ...
async def materialize_file_refs(
    store: ObjectStore, data: object, *, upstream_store: ObjectStore | None = None
) -> object:
    """Download all durable FileReferences in *data* to local temp files.

    Each ref is read from the store it names: *upstream_store* for
    ``store=UPSTREAM`` (what ``App.download`` / ``App.upload`` return in a
    two-store deployment), *store* for everything else.

    Handles:

    * Normal case: ``local_path`` is ``None`` → download + write sidecar.
    * Retry on different worker: ``local_path`` set but file gone → download.
    * Missing sidecar: file exists but no ``.sha256`` sidecar → validate
      against stored sidecar; skip download if hashes agree.
    * Corrupt file: sidecar mismatch → re-download.

    Returns:
        New object tree with all durable FileReferences replaced by local
        ones (``local_path`` set, ``.sha256`` sidecar written).
    """
    return await _replace_refs(
        data, store, "materialize", upstream_store=upstream_store
    )
