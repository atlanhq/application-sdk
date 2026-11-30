"""Disk-backed dictionary backed by RocksDB.

Provides a dict-like interface (implements ``collections.abc.MutableMapping``)
for storing key-value pairs on disk, optimized for write-heavy connector
workloads (entity location maps, lineage processing, metadata verification,
etc.).

Replaces the historical `sqlitedict` pattern that several connectors adopted
locally. `sqlitedict` is unmaintained and has no upstream fix for
CVE-2024-35515 (pickle-based arbitrary code execution), which made it a
chronic allowlist entry across our scan pipeline.

``rocksdict`` is a core SDK dependency, so no extra is needed.

Related: ``application_sdk.common.incremental.storage.rocksdb_utils``
provides a lower-level Rdict factory (``create_states_db`` /
``close_states_db``) used by TableScope for incremental-extract state. The
two utilities coexist deliberately — TableScope wants raw Rdict, callers
that want dict-like semantics want this class.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import weakref
from collections.abc import Callable, Iterator, MutableMapping
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, ParamSpec, Self, TypeAlias, TypeVar

from application_sdk import constants
from application_sdk.observability.logger_adaptor import get_logger

__all__ = [
    "ROCKSDB_KEY_TYPES",
    "SpillableDict",
    "SpillableKey",
]


logger = get_logger(__name__)

# Optional dependency. For static type checking we always reference the real
# rocksdict symbols so pyright sees the proper types throughout the file. At
# runtime we fall back to None and raise a clear ImportError in __init__ if
# the [storage] extra isn't installed.
if TYPE_CHECKING:
    from rocksdict import BlockBasedOptions, Options, Rdict, WriteOptions
else:
    try:
        from rocksdict import BlockBasedOptions, Options, Rdict, WriteOptions
    except ImportError:  # conformance: ignore[E008,E009] optional dep rocksdict not installed; sentinel fallback
        Rdict = None
        Options = None
        BlockBasedOptions = None
        WriteOptions = None

# The key types rocksdict itself accepts. Anything outside this union is
# rejected internally by ``key_may_exist`` / ``__getitem__`` with an
# unhelpful TypeError; SpillableDict's defensive guards filter on this
# set so callers see either standard dict-style misses (reads) or a
# clear typed error (writes).
#
# ``SpillableKey`` is exported as the call-side type hint so static
# checkers surface bad-key usage at the caller (e.g. ``d[None] = v``
# becomes a type error against this union); ``ROCKSDB_KEY_TYPES`` is
# the runtime tuple used for ``isinstance`` guards in the methods
# below, since unions aren't valid second arguments to ``isinstance``.
SpillableKey: TypeAlias = str | int | float | bool | bytes
ROCKSDB_KEY_TYPES: tuple[type, ...] = (str, int, float, bool, bytes)

_T = TypeVar("_T")
_P = ParamSpec("_P")

#: Parent directory for new stores, set by :func:`_run_with_spill_parent_dir`
#: for the length of one call. ``None`` means ``TEMPORARY_PATH``.
_SPILL_PARENT_DIR: ContextVar[str | None] = ContextVar(
    "_SPILL_PARENT_DIR", default=None
)


def _spill_parent_dir() -> str:
    """Return the directory a new store's temp dir is created in.

    The per-call override when one is set, else ``TEMPORARY_PATH`` — the SDK's
    scratch root, never the system temp dir, so a store left behind by a killed
    process lands somewhere the SDK owns and sweeps rather than on the node's
    root disk. Absolute, so cleanup still finds it if the cwd changes.
    """
    parent = _SPILL_PARENT_DIR.get() or constants.TEMPORARY_PATH
    os.makedirs(parent, exist_ok=True)
    return os.path.abspath(parent)


def _run_with_spill_parent_dir(
    spill_dir: str, func: Callable[_P, _T], *args: _P.args, **kwargs: _P.kwargs
) -> _T:
    """Call ``func`` with every SpillableDict it opens created under ``spill_dir``.

    Takes ownership of ``spill_dir``: it is removed when ``func`` returns or
    raises. That covers a child whose parent stopped waiting (a cancelled
    caller), which no parent-side cleanup can reach.

    Module-level so it pickles by reference: a parent that runs ``func`` in an
    isolated child passes this as the child's function, and removes
    ``spill_dir`` itself if the child is killed — no ``close()``, ``finally``
    or finalizer runs on SIGKILL. The ContextVar is reset on return, so a
    pooled child that serves the next call starts clean.
    """
    token = _SPILL_PARENT_DIR.set(spill_dir)
    try:
        return func(*args, **kwargs)
    finally:
        _SPILL_PARENT_DIR.reset(token)
        shutil.rmtree(spill_dir, ignore_errors=True)


def _release_store(db: Rdict, temp_dir: str) -> None:
    """Close ``db`` and remove ``temp_dir``. The finalizer body.

    Module-level and given only the store and its path — never the instance —
    so the finalizer holds no reference that would keep the instance alive.
    """
    try:
        db.close()
    except Exception:
        logger.warning("Failed to close RocksDB cleanly", exc_info=True)
    shutil.rmtree(temp_dir, ignore_errors=True)


class SpillableDict(MutableMapping):
    """A disk-backed dictionary using RocksDB.

    Implements ``collections.abc.MutableMapping`` — ``pop``, ``update``,
    ``setdefault``, ``keys()``, ``values()``, ``clear()``, etc. are all
    available from the ABC, built on the five abstract methods this class
    overrides (``__setitem__``, ``__getitem__``, ``__delitem__``,
    ``__iter__``, ``__len__``).

    Backed by RocksDB, optimized for write-heavy workloads via LSM-tree
    storage. RocksDB handles write buffering internally via MemTable, so
    callers don't need to manage explicit commits.

    The backing store is a temporary directory created on construction under
    ``TEMPORARY_PATH`` (not the system temp dir) and removed on ``close()`` /
    context-manager exit. Use only for ephemeral per-run state — there is no
    API for persistent reuse across runs.

    **Supported key types**: ``str``, ``int``, ``float``, ``bool``, ``bytes``
    (whatever RocksDB itself accepts via rocksdict). These are exposed as
    the ``SpillableKey`` typealias for static checkers. Note: unlike ``dict``,
    ``bool`` / ``int`` / ``float`` keys do **not** collide — rocksdict encodes
    them as distinct byte sequences, so ``d[1]`` and ``d[True]`` are separate
    entries.

    **Reads of unsupported / typo'd keys** are handled defensively to
    match the standard ``dict`` contract that ``sqlitedict`` migrations
    expect — so callers can probe optimistically without wrapping every
    access:

    - ``d.get(bad_key, default)`` returns ``default`` (instead of raising
      from rocksdict's ``key_may_exist`` internals).
    - ``bad_key in d`` returns ``False``.
    - ``d[bad_key]`` raises ``KeyError`` (matches dict for missing keys).
    - ``del d[bad_key]`` raises ``KeyError``.

    **Writes of unsupported keys raise ``TypeError`` loudly**, including
    ``d[None] = v``. Silently dropping writes hides caller bugs and turns
    into data loss; if a caller has a "skip when key is None" semantic,
    they should express it explicitly at the call site:

        if key is not None:
            d[key] = value

    **Iteration order is RocksDB key order (lexicographic), not insertion
    order.** Callers that need insertion order must track it themselves —
    iterating a ``SpillableDict`` is not equivalent to iterating a Python
    ``dict``.

    **Not thread-safe.** Serialize access externally if multiple threads or
    coroutines may touch the same key.

    **Caveat on untrusted data.** Values are pickled by RocksDict on write and
    unpickled on read. Do not store data whose bytes are attacker-controllable
    (raw payloads from untrusted HTTP, arbitrary user-provided blobs, etc.) —
    the unpickle-on-read is the same risk surface that CVE-2024-35515 named
    for sqlitedict. This class is appropriate for caching trusted-source
    metadata (rows from authenticated data sources, lineage graphs, location
    maps); it is not a hardened deserializer. Auditors of the migration
    follow-up PRs should verify what the caller actually stores here.

    **Cleanup safety net.** Each instance registers a ``weakref.finalize``
    cleanup, so the temp directory is removed when an unclosed instance is
    garbage-collected, or at interpreter exit if it is still alive then.
    Prefer the context manager — collection timing is not guaranteed, and
    nothing runs if the process is killed.

    Example::

        with SpillableDict() as d:
            d["k"] = [1, 2, 3]
            d.append_to_key("k", 4)
            assert d["k"] == [1, 2, 3, 4]
            for k, v in d.items():
                ...

    Notes:
        - ``__len__`` is exact (O(n)) — honors MutableMapping's exact-len
          contract. Use ``approximate_size()`` for a constant-time hint.
        - Iteration is in RocksDB's internal key order, not insertion order.
    """

    def __init__(self) -> None:
        if Rdict is None:
            # rocksdict ships Rdict/Options/BlockBasedOptions/WriteOptions as a unit;
            # checking one is sufficient.
            raise ImportError(
                "rocksdict is required for SpillableDict. It is a core "
                "dependency of atlan-application-sdk, so this environment "
                "has had it removed — reinstall the SDK."
            )

        self._temp_dir = tempfile.mkdtemp(
            prefix="atlan_spillable_dict_", dir=_spill_parent_dir()
        )
        # Wrap the rest of init: if Options()/BlockBasedOptions()/Rdict()
        # raises (or KeyboardInterrupt fires mid-construction), the
        # tempfile.mkdtemp above has already created the directory but
        # cleanup paths (finalizer / close / __exit__) aren't reachable yet.
        # Catch BaseException so SIGINT-during-init still cleans up.
        try:
            options = Options()
            # Smaller MemTable than RocksDB's 64MB default — connectors often
            # spin up many of these in parallel under tight memory limits.
            options.set_write_buffer_size(16 * 1024 * 1024)  # 16MB
            # Bloom filter for fast negative lookups in get() / __contains__.
            # 10 bits/key gives ~1% false-positive rate; we don't subscribe
            # to a hot read path that needs more.
            bbo = BlockBasedOptions()
            bbo.set_bloom_filter(bits_per_key=10, block_based=False)
            options.set_block_based_table_factory(bbo)
            self._db = Rdict(self._temp_dir, options=options)
            # No write-ahead log: the store lives in a temp dir that is
            # removed on close, so there is nothing to recover after a
            # crash. Skipping the WAL cuts put latency roughly 10x.
            write_options = WriteOptions()
            write_options.disable_wal = True
            self._db.set_write_options(write_options)
        # conformance: ignore[E004] init cleanup guard; cleans temp dir then re-raises so no swallowing occurs
        except BaseException:
            shutil.rmtree(self._temp_dir, ignore_errors=True)
            raise

        # Safety net: removes the dir when an unclosed instance is collected,
        # and at interpreter exit (finalize registers its own atexit hook) if
        # it is still alive. It holds the store and the path, not self, so the
        # instance stays collectable. Calling it is idempotent, which is what
        # makes close() idempotent.
        self._finalizer = weakref.finalize(
            self, _release_store, self._db, self._temp_dir
        )

    def __setitem__(self, key: SpillableKey, value: Any) -> None:
        # Reminder: value is pickled. See class docstring's "Caveat on
        # untrusted data" — don't store attacker-controllable bytes here.
        if not isinstance(key, ROCKSDB_KEY_TYPES):
            # conformance: ignore[E012] MutableMapping protocol requires TypeError; changing would break the public key-validation contract
            raise TypeError(
                f"SpillableDict keys must be one of "
                f"(str, int, float, bool, bytes); "
                f"got {type(key).__name__}"
            )
        self._db[key] = value

    def __getitem__(self, key: SpillableKey) -> Any:
        # Reads of an unsupported key type are a guaranteed miss
        # (couldn't have been stored, since __setitem__ rejects them).
        # Match standard dict semantics for misses: KeyError.
        if not isinstance(key, ROCKSDB_KEY_TYPES):
            # conformance: ignore[E012] MutableMapping ABC requires KeyError for missing keys; changing would break the MutableMapping protocol
            raise KeyError(key)
        return self._db[key]

    def __delitem__(self, key: SpillableKey) -> None:
        # rocksdict's __delitem__ maps to RocksDB Delete, which is a no-op
        # on missing keys (writes a tombstone unconditionally). We want
        # standard dict semantics — match what sqlitedict callers expect.
        # Bloom filter short-circuits the negative case; the explicit
        # `in self._db` check handles bloom-filter false positives.
        # The isinstance guard prevents key_may_exist from raising on
        # unsupported types — those just KeyError, like dict.
        if not isinstance(key, ROCKSDB_KEY_TYPES):
            # conformance: ignore[E012] MutableMapping ABC requires KeyError for missing keys; changing would break the MutableMapping protocol
            raise KeyError(key)
        if not self._db.key_may_exist(key) or key not in self._db:
            # conformance: ignore[E012] MutableMapping ABC requires KeyError for missing keys; changing would break the MutableMapping protocol
            raise KeyError(key)
        del self._db[key]

    def get(self, key: SpillableKey, default: Any = None) -> Any:
        # Reads with an unsupported key type can never hit anything
        # (writes reject them), so return the default rather than
        # forwarding to ``key_may_exist`` (which would raise).
        if not isinstance(key, ROCKSDB_KEY_TYPES):
            return default
        # Bloom filter short-circuits the disk read when RocksDB can prove
        # the key is absent.
        if not self._db.key_may_exist(key):
            return default
        return self._db.get(key, default)

    # items() is NOT overridden — MutableMapping's default ItemsView
    # (backed by __iter__ + __getitem__) preserves the ABC contract
    # (supports len(d.items()), repeated iteration, containment checks).
    # An override that returns a generator would silently violate that
    # contract for marginal perf gain.

    def __iter__(self) -> Iterator[SpillableKey]:
        # Rdict.keys() walks SST keys without ever reading + unpickling
        # values — both faster and narrower than .items() since `for k in d:`
        # has no reason to touch the pickle surface.
        # rocksdict's keys() returns Iterator[str|int|float|bytes|bool] (the
        # supported key types); annotation matches the union directly.
        return iter(self._db.keys())

    def __contains__(self, key: object) -> bool:
        # Protocol signature uses `object`. rocksdict raises on unsupported
        # key types (and on None) — match dict's behavior of returning
        # False for anything we couldn't possibly have stored.
        if not isinstance(key, ROCKSDB_KEY_TYPES):
            return False
        return key in self._db

    def __len__(self) -> int:
        """Exact key count.

        Iterates RocksDB's keyspace once (O(n)) to honor MutableMapping's
        exact-len contract — `bool(d)` / `len(d) == 0` must answer correctly,
        and RocksDB's internal estimate can be wrong on either side.

        Use ``approximate_size()`` if you need a constant-time hint on a
        large store.
        """
        # rocksdict's Rdict.__iter__ has different semantics than .keys()
        # and triggers KeyError mid-iteration. Use .keys() explicitly so
        # this delegates to RdictKeysIter — not the default __iter__.
        return sum(1 for _ in self._db.keys())

    def approximate_size(self) -> int:
        """RocksDB's estimated key count — O(1), may be inaccurate.

        Fast alternative to ``len()`` when an exact count isn't needed
        (progress logging, sizing heuristics, etc.). Returns RocksDB's
        ``rocksdb.estimate-num-keys`` property, which counts insertions
        without subtracting deletes — so it can over-count, and on a
        freshly-flushed table it can briefly under-count.
        """
        return int(self._db.property_value("rocksdb.estimate-num-keys") or "0")

    def append_to_key(self, key: SpillableKey, value: Any) -> None:
        """Append a value to the list stored at ``key``.

        Read-modify-write list append. **Not atomic, not thread-safe.**
        Two threads or coroutines racing on the same key will lose updates;
        serialize access externally if that's possible in your call site.

        **Performance — O(N²) for repeated appends to the same key.** Each
        call unpickles the whole list, appends, and repickles. Building a
        K-element list this way costs O(K²) bytes shuffled through pickle.
        For known-large lists, prefer a flattened layout where each list
        element gets its own key (e.g. ``"prefix/0"``, ``"prefix/1"``, ...
        plus a separate ``"prefix/count"``) so each append is O(1).

        **Note on untrusted data:** the value gets pickled on write and
        unpickled on subsequent reads (including the read inside this method).
        Don't pass attacker-controllable bytes here — see the class-level
        "Caveat on untrusted data" section.

        Args:
            key: Dictionary key (must be a supported primitive type). Creates a
                new list if absent. Raises ``TypeError`` for unsupported types
                (including ``None``) — same contract as ``__setitem__``.
            value: Value to append to the list at ``key``.
        """
        if not isinstance(key, ROCKSDB_KEY_TYPES):
            # conformance: ignore[E012] MutableMapping protocol requires TypeError; changing would break the public key-validation contract
            raise TypeError(
                f"SpillableDict keys must be one of "
                f"(str, int, float, bool, bytes); "
                f"got {type(key).__name__}"
            )
        current = self.get(key, [])
        current.append(value)
        self[key] = current

    def close(self) -> None:
        """Close the database and remove its temporary directory.

        Idempotent: safe to call multiple times.
        """
        self._cleanup()

    def _cleanup(self) -> None:
        self._finalizer()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._cleanup()
