"""Object-store key normalisation and the SDK's one dot-segment rule.

Obstore-free, so every reader of a caller-supplied path can import it: the
contracts and the dispatch path (loaded in the workflow sandbox), the
consolidated API host (whose wheel ships no ``obstore``), and the worker's
storage layer. :mod:`application_sdk.storage.ops` re-exports
:func:`normalize_key` under its long-standing name.

Before this module, each caller-supplied path field carried its own ``..``
check, and they disagreed: some split on ``/`` only, so ``a\\..\\b`` passed
them and :func:`normalize_key` then turned it into ``a/../b``. Every such check
now goes through :func:`has_unsafe_segment` or
:func:`require_safe_relative_key`, and
``tests/unit/test_no_inline_dot_segment_checks.py`` fails on a new inline one.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import ClassVar

from application_sdk import _env
from application_sdk.errors.leaves import InvalidInputValueError

__all__ = [
    "has_unsafe_segment",
    "normalize_key",
    "require_non_root_key",
    "require_safe_relative_key",
    "StorageRootKeyError",
    "UnsafeRelativeKeyError",
]

# Both separators: a backslash is the path separator on Windows workers, and
# normalize_key turns it into "/" in a store key.
_SEGMENT_SEPARATORS = ("/", "\\")
_DOT_SEGMENTS = frozenset({".", ".."})


@dataclass(kw_only=True)
class UnsafeRelativeKeyError(InvalidInputValueError):
    """A caller-supplied key or path segment is empty, has a dot segment or a NUL.

    Still a ``ValueError``, so a pydantic ``field_validator`` that calls
    :func:`require_safe_relative_key` reports it as a validation error. The
    rejected value is never put in the message: it is caller input.
    """

    code: ClassVar[str] = "INVALID_INPUT_UNSAFE_RELATIVE_KEY"
    message: str = (
        "Invalid key: it must be non-empty, with no '.' or '..' segment and no NUL"
    )


@dataclass(kw_only=True)
class StorageRootKeyError(InvalidInputValueError):
    """A caller-supplied key or prefix names the root of the store.

    An empty key, ``"/"``, or the staging root itself (``./local/tmp``)
    all normalise to ``""``. Used as a prefix, that is every object in the
    bucket — every app's data — so a list, download or delete on it acts on
    the whole store. Raised by :func:`require_non_root_key`, the one guard
    every storage call that takes a caller-supplied key or prefix shares.

    Still a ``ValueError``, so a pydantic validator that calls the guard
    reports it as a validation error. The rejected value is never put in the
    message: it is caller input.
    """

    code: ClassVar[str] = "INVALID_INPUT_STORAGE_ROOT_KEY"
    message: str = (
        "Invalid key: it is empty or names the store root, so the call would "
        "act on every object in the store"
    )


def normalize_key(key: str) -> str:
    """Normalise a local or object-store path into a clean object-store key.

    Mirrors the behaviour of the deprecated ``ObjectStore.as_store_key()``
    to provide a smooth v2 → v3 migration path.  Accepts any of:

    * Local SDK staging paths (``./local/tmp/artifacts/...``) — the
      ``TEMPORARY_PATH`` prefix is stripped so callers get
      ``artifacts/...`` regardless of where the temp root is mounted.
    * Absolute paths (``/data/output.parquet`` → ``data/output.parquet``).
    * Already-relative store keys (``artifacts/foo/bar.jsonl``) — returned
      unchanged (normalisation is a no-op for clean keys).

    Backslashes are converted to forward slashes and leading/trailing slashes
    are stripped so the result is always a clean relative key.  A drive
    letter on a path outside the staging area (``C:\\Users\\...`` on Windows)
    is dropped too: object-store keys are never anchored to a drive, and the
    LocalStore backend cannot append one to its root.  ``splitdrive`` is a
    no-op on POSIX.

    This is the SDK's only local-path → store-key normaliser;
    ``application_sdk.execution.get_object_store_prefix`` delegates here.

    Args:
        key: Raw key, local path, or staging path to normalise.

    Returns:
        Normalised object-store key, or empty string for empty input.
    """
    if not key:
        return ""

    abs_path = os.path.abspath(key)
    abs_temp_path = os.path.abspath(_env.temporary_path())
    try:
        common_path = os.path.commonpath([abs_path, abs_temp_path])
        if common_path == abs_temp_path:
            # Path is inside the staging area — strip the staging prefix.
            normalized = os.path.relpath(abs_path, abs_temp_path).replace(os.sep, "/")
        else:
            normalized = os.path.splitdrive(key)[1]
    except ValueError:  # conformance: ignore[E009] os.path.commonpath raises on mixed Windows drives; simple-strip fallback
        # os.path.commonpath raises on mixed Windows drives; fall back to simple strip.
        normalized = os.path.splitdrive(key)[1]

    normalized = normalized.replace("\\", "/").replace(os.sep, "/").strip("/")
    # os.path.relpath resolves the staging root itself to "."; treat as store root.
    return "" if normalized == "." else normalized


def has_unsafe_segment(value: str) -> bool:
    """Whether *value* has a NUL, or a ``.`` or ``..`` segment.

    Segments are split on ``/`` and ``\\`` both — the separators
    :func:`normalize_key` reads — so ``a\\..\\b`` counts as a ``..`` segment
    on every platform. Use this on a value that is composed into a key or a
    path *as given* (a workflow ID, an upload prefix, a file name). An empty
    value is not refused here; a field that must be non-empty says so itself,
    or calls :func:`require_safe_relative_key`.
    """
    if "\x00" in value:
        return True
    segments = [value]
    for sep in _SEGMENT_SEPARATORS:
        segments = [part for segment in segments for part in segment.split(sep)]
    return not _DOT_SEGMENTS.isdisjoint(segments)


def require_safe_relative_key(value: str, *, field: str) -> str:
    """Return *value* as a normalised relative store key, or refuse it.

    Normalises first (:func:`normalize_key`: staging prefix, backslashes,
    leading and trailing separators and a drive letter all go, so the result
    is never absolute), then refuses a NUL, an empty key, and a ``.`` or
    ``..`` segment. Judging the normalised key is what lets a
    ``./local/tmp/...`` staging path through while ``a\\..\\b`` (which
    normalises to ``a/../b``) is refused; callers must use the returned key,
    not *value*.

    Args:
        value: The caller-supplied key, prefix or path.
        field: The input field it came from, carried on the error.

    Returns:
        The normalised key.

    Raises:
        UnsafeRelativeKeyError: *value* is empty once normalised, or has a NUL
            or a dot segment. The value is never put in the error.
    """
    key = normalize_key(value)
    if not key or "\x00" in value or has_unsafe_segment(key):
        raise UnsafeRelativeKeyError(field=field)
    return key


def require_non_root_key(
    value: str | None, *, field: str, normalize: bool = True
) -> str:
    """Return *value* as a normalised store key, or refuse the store root.

    The shared root-key guard: every storage call that lists, downloads or
    deletes under a caller-supplied key or prefix runs it before touching the
    store. ``None``, ``""``, ``"/"``, ``"./local/tmp"`` and ``"./local/tmp/"``
    all normalise (:func:`normalize_key`) to ``""``, which as a prefix lists
    the whole bucket. Only the root is refused here; dot segments are
    :func:`require_safe_relative_key`'s concern.

    Args:
        value: The caller-supplied key or prefix, or ``None`` when none was
            given.
        field: The input field it came from, carried on the error.
        normalize: When ``False``, *value* is a raw store key the caller
            will use as given (a storage call's ``normalize=False``): it is
            returned unchanged, and refused only when it is empty or all
            ``/`` — the raw spellings of the root. A raw ``./local/tmp`` is
            a literal key, not the staging root, so it passes.

    Returns:
        The normalised key (or, with ``normalize=False``, *value* as given),
        never empty.

    Raises:
        StorageRootKeyError: *value* is ``None`` or names the store root. The
            value is never put in the error.
    """
    if not normalize:
        if not (value or "").strip("/"):
            raise StorageRootKeyError(field=field)
        return value or ""
    key = normalize_key(value or "")
    if not key:
        raise StorageRootKeyError(field=field)
    return key
