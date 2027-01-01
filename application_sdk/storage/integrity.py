"""Byte-level integrity validation for every SDK file transfer (FND-306).

Why this module exists
----------------------
A producing app that dies mid-write — the motivating case was ``ENOSPC``
during a carry-forward state write — leaves a *truncated* artifact in the
object store and still reports success. The consuming app then downloads that
file on every retry and fails deep inside its parser (``Malformed JSON …
unexpected end of data``), burning the whole retry budget on a deterministically
corrupt input and attributing the failure to the consumer instead of the
producer.

Nothing in that chain is a parser problem, so no parser can fix it. The check
belongs at the byte layer both apps already share: the transfer primitives in
:mod:`application_sdk.storage.ops` and
:mod:`application_sdk.storage.chunked`. Every upload and download in the SDK —
``App.upload``/``App.download``, ``FileReference`` persist/materialise, batch
prefix transfers, incremental-state fetches, the writer chunk uploads — funnels
through those three functions, so validating there is what makes the guarantee
uniform rather than per-call-site.

The protocol
------------
**Upstream (upload).** ``upload_file`` records the local file's size before it
starts reading and compares it against the bytes it actually streamed. A file
that *shrank* under the reader was truncated mid-upload, so what landed in the
store is a prefix of the artifact the caller asked for →
:class:`~application_sdk.storage.errors.StorageIntegrityError`. (A file that
*grew* is not an error: the reader consumed everything up to EOF, so the object
is self-consistent — it is just newer than the caller's stat.) After the writer
closes, a HEAD confirms the store actually recorded the bytes we sent; a
mismatch is a dependency failure (``StorageError``), not a data defect. Finally
the SHA-256 computed during the upload pass is written to a ``{key}.sha256``
sidecar, which is what gives a *different process* something to verify against.

**Downstream (download).** Every download compares the bytes written to disk
against the size the store declared for the object. When a sidecar exists (or
the caller supplies the expected digest via ``expected_sha256=``), the
downloaded content is hashed and compared: a mismatch means the object is
corrupt at source and is raised as a non-retryable ``StorageIntegrityError``
naming the key, the expected digest, and the observed one.

Both checks are governed by ``ATLAN_STORAGE_VERIFY_TRANSFERS`` (see
:data:`~application_sdk.constants.STORAGE_VERIFY_TRANSFERS`); sidecar *emission*
is separately governed by ``ATLAN_STORAGE_WRITE_SIDECARS``.

What this does NOT prove
------------------------
The sidecar attests to **the bytes the SDK read at upload time**, not to the
artifact being semantically complete. A producer that wrote a truncated file to
disk and *then* handed it to ``upload_file`` gets a sidecar recording the
truncated content as the expected digest, and every downstream check passes: as
far as the transfer layer can tell, exactly the intended bytes moved.

Closing that half needs the producer to never leave partial output at an
artifact's real name in the first place, which is
:mod:`application_sdk.common.atomic` (FND-318): every SDK writer stages its
bytes elsewhere and renames them into place, so a write that fails leaves the
final path either absent or holding the previous complete artifact — there is
nothing partial for this module to faithfully record. That is the producer-side
half, and it belongs in the SDK for the same reason this module does: the SDK
owns the writers apps actually use.

What the machinery here buys *on top of* that is narrower and still worth
having:

* a file truncated *while the upload is reading it* is caught (local-shrink);
* any corruption after a good upload — a rewrite, a partial restore, a
  half-completed multipart — is caught on the next download instead of
  surfacing as a parser error in whatever reads it next;
* the failure is attributed to the artifact and its producing key, rather than
  to the consumer that happened to open it.

This module holds no store state: it is the single definition of the sidecar
key convention, the digest helpers, and the comparison predicates that
``ops``/``chunked`` call. ``storage.batch``, ``storage.transfer`` and
``storage.reference`` re-export from here rather than keeping their own copies.
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

from application_sdk import _storage_classify
from application_sdk._logging import get_logger
from application_sdk._runtime.offload import raise_if_offload_abandoned, run_in_thread
from application_sdk.storage._positional import keyword_only_after

if TYPE_CHECKING:
    from pathlib import Path

    from obstore.store import ObjectStore

    from application_sdk.storage.ops import BoundStore

__all__ = [
    "check_local_file_stable",
    "check_transfer_digest",
    "check_transfer_size",
    "is_sidecar_key",
    "read_expected_digest",
    "sha256_file",
    "sidecar_key",
    "SIDECAR_SUFFIX",
    "sidecar_writes_enabled",
    "verification_enabled",
    "write_digest_sidecar",
]


logger = get_logger(__name__)

# The sidecar key convention is defined once, in the obstore-free module the
# API host shares (its file upload route writes the same sidecar), and
# re-exported here, where every worker caller already imports it from.
SIDECAR_SUFFIX = _storage_classify.SIDECAR_SUFFIX

#: Suffix of the resumable-download checkpoint written by ``storage.chunked``.
#: Listed here so the sidecar lookup can skip keys that are themselves
#: SDK-internal bookkeeping rather than user artifacts.
_TRANSFER_STATE_SUFFIX = _storage_classify.TRANSFER_STATE_SUFFIX


sidecar_key = _storage_classify.sidecar_key
is_sidecar_key = _storage_classify.is_sidecar_key


def _is_sha256_hex(value: str) -> bool:
    """Return ``True`` when *value* is a well-formed SHA-256 hex digest."""
    return len(value) == 64 and all(c in "0123456789abcdefABCDEF" for c in value)


def _is_internal_key(key: str) -> bool:
    """Return ``True`` for SDK bookkeeping objects that never carry a sidecar.

    Looking up ``{key}.sha256.sha256`` would be a guaranteed-miss round trip on
    every sidecar write, and the transfer-state checkpoint is local-only
    bookkeeping whose content is rewritten in place. The rule is the shared
    one (:func:`application_sdk._storage_classify.is_internal_key`).
    """
    return _storage_classify.is_internal_key(key)


def verification_enabled(verify: bool | None) -> bool:
    """Resolve a per-call ``verify`` flag against the deployment kill-switch.

    ``None`` (the default at every call site) follows
    ``ATLAN_STORAGE_VERIFY_TRANSFERS``; an explicit ``True``/``False`` wins so
    a caller that knows better — a probe writing throwaway bytes, a test — can
    opt out without touching the environment.
    """
    if verify is not None:
        return verify
    from application_sdk.storage import (  # noqa: PLC0415 — circular: storage/__init__.py loads sibling modules
        _settings,
    )

    return _settings.verify_transfers()


def sidecar_writes_enabled(write_sidecar: bool | None) -> bool:
    """Resolve a per-call ``write_sidecar`` flag against the kill-switch."""
    if write_sidecar is not None:
        return write_sidecar
    from application_sdk.storage import (  # noqa: PLC0415 — circular: storage/__init__.py loads sibling modules
        _settings,
    )

    return _settings.write_sidecars()


def _sha256_file_sync(path: Path) -> str:
    """Compute the SHA-256 hex digest of a local file (streaming, 1 MiB reads)."""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            # Per 1 MiB read: a multi-GB hash whose caller was cancelled
            # stops instead of reading the rest of the file for nobody.
            raise_if_offload_abandoned()
            h.update(chunk)
    return h.hexdigest()


async def sha256_file(path: Path) -> str:
    """Hash a local file in a worker thread.

    :func:`_sha256_file_sync` reads and digests the whole file with no
    ``await``; calling it on the event loop blocks the loop for the full
    read+hash. A blocked loop cannot run the SDK's auto-heartbeat coroutine, so
    a large-file verification would heartbeat-time-out the activity even while
    making progress (ADR-0010, P031).

    ``run_in_thread`` also dispatches to the SDK's dedicated blocking pool
    rather than asyncio's default executor, which Temporal's own SDK uses for
    internal scheduling — sharing that pool risks exhausting it.
    """
    return await run_in_thread(_sha256_file_sync, path)


async def read_expected_digest(
    store: BoundStore | ObjectStore | None,
    key: str,
    *,
    sidecar_present: bool | None = None,
) -> str | None:
    """Return the digest recorded in ``{key}.sha256``, or ``None`` if absent.

    Absent is the normal case for an object a non-SDK producer wrote, or one
    uploaded before sidecars existed, so it is not an error — the caller simply
    has nothing to verify against and proceeds unverified.

    A sidecar that cannot be *read* (permission denied, I/O error) is logged at
    WARNING and treated as absent. Making verification a hard dependency on a
    second key being readable would let an IAM policy that covers data objects
    but not sidecars break every download in the fleet — a worse failure than
    the unverified transfer it would be protecting against. The WARNING is what
    keeps the lost coverage visible.

    Args:
        store: Store holding the object.
        key: Data-object key (**not** the sidecar key).
        sidecar_present: What a prior listing already established about the
            sidecar. ``False`` short-circuits with no request at all — a
            listing is the only miss trusted without asking the store. ``True``
            or ``None`` (no prior knowledge) go straight to the GET.

    Why a GET and never a HEAD probe first: a blobstorage gateway instance
    whose routes have not synced answers HEAD with a 404 that has no body, so
    the storage layer cannot tell it from a missing key, and a false "no
    sidecar" here downloads the object unverified with no warning. A GET's 404
    carries the gateway's body, so the storage seam recognises and retries it,
    and a real 404 still comes back as ``None``. Confirming a HEAD miss would
    need that same GET (or a listing) anyway, so the HEAD would only add a
    round trip to every sidecar that exists. That holds with or without the
    gateway problem, so this stays a GET after it is fixed.
    """
    if _is_internal_key(key) or sidecar_present is False:
        return None
    from application_sdk.storage.ops import (  # noqa: PLC0415 — circular: ops imports this module at top level
        _get_bytes,
    )

    skey = sidecar_key(key)
    try:
        raw = await _get_bytes(skey, store, normalize=False)
    # conformance: ignore[E002] unreadable sidecar degrades to unverified-with-WARNING by design; see docstring
    except Exception:
        logger.warning(
            "Could not read the integrity sidecar '%s' — continuing without "
            "verifying the transfer of '%s'",
            skey,
            key,
            exc_info=True,
        )
        return None
    if raw is None:
        return None

    digest = raw.decode(errors="replace").strip()
    if not _is_sha256_hex(digest):
        # Only our own format is trustworthy as an expectation. Anything else
        # is an object that happens to sit at this key — a stray file, a
        # half-written sidecar, another tool's metadata. Comparing against it
        # would fail a *healthy* artifact with a non-retryable corruption
        # error, which is a worse outcome than not verifying this one file.
        logger.warning(
            "Integrity sidecar '%s' does not contain a SHA-256 hex digest "
            "(%d chars) — continuing without verifying the transfer of '%s'",
            skey,
            len(digest),
            key,
        )
        return None
    # Lowercased to match ``hashlib.hexdigest()``. Hex is case-insensitive, so
    # an uppercase sidecar describes the same bytes — comparing it raw would
    # report a healthy artifact as corrupt.
    return digest.lower()


@keyword_only_after("key")
async def write_digest_sidecar(
    store: BoundStore | ObjectStore | None,
    key: str,
    digest: str,
) -> None:
    """Write ``{key}.sha256`` so a downstream reader can verify *key*.

    Best-effort: a store that accepted the object but rejects the sidecar
    should not fail the upload — the object is intact, it just cannot be
    verified later. The failure is logged at WARNING so the loss of coverage
    is visible rather than silent.
    """
    if _is_internal_key(key):
        return
    from application_sdk.storage.ops import (  # noqa: PLC0415 — circular: ops imports this module at top level
        _put,
    )

    try:
        await _put(sidecar_key(key), digest.encode(), store, normalize=False)
    # conformance: ignore[E002] best-effort sidecar; the object itself uploaded fine and the failure is logged with its classified cause
    except Exception as exc:  # noqa: BLE001 — best-effort sidecar; logged at WARNING with the classified cause
        # ``_put`` raises a StorageError chained to the store's own exception;
        # the shared table reads that one.
        cause = exc.__cause__ if isinstance(exc.__cause__, Exception) else exc
        failure = _storage_classify.classify_storage_failure(cause)
        # Only the classified evidence and the exception types: the store's
        # message and traceback can quote a signed URL or the store's
        # credential, and the API host, which runs this same write, logs only
        # what it classified.
        # conformance: ignore[L004] exc_info would log that message, and the credential with it.
        logger.warning(
            "Integrity sidecar write failed for key '%s' (%s from %s: %s, "
            "http_status=%s, provider_code=%s): the object was stored, but "
            "downstream readers cannot verify it",
            key,
            type(exc).__name__,
            type(cause).__name__,
            failure.kind.value,
            failure.http_status,
            failure.provider_code,
        )


async def _discard_digest_sidecar(
    store: BoundStore | ObjectStore | None,
    key: str,
) -> None:
    """Remove ``{key}.sha256`` before *key* is overwritten.

    An upload writes the object first and its sidecar last, so a process
    killed between the two PUTs used to leave the new bytes paired with the
    digest of the bytes they replaced, and every later verified read reported
    a healthy object as corrupt (non-retryable). With the old sidecar removed
    first, an interrupted overwrite leaves no sidecar at all: the object reads
    back unverified rather than failing as corrupt.

    Best-effort, like :func:`write_digest_sidecar`: a missing sidecar (the
    first write of *key*) is the normal case, and a failed delete is logged
    at WARNING and the upload goes on, since the object write itself is not
    affected by it.
    """
    if _is_internal_key(key):
        return
    from application_sdk.storage.ops import (  # noqa: PLC0415 — circular: ops imports this module at top level
        _delete_key,
        _resolve_store,
    )

    try:
        # Returns False for a key that is not there: nothing to do.
        await _delete_key(sidecar_key(key), _resolve_store(store))
    # conformance: ignore[E002] best-effort pre-overwrite cleanup; the failure is logged with its classified cause and the upload proceeds
    except Exception as exc:  # noqa: BLE001 — best-effort cleanup; logged at WARNING with the classified cause
        cause = exc.__cause__ if isinstance(exc.__cause__, Exception) else exc
        failure = _storage_classify.classify_storage_failure(cause)
        # Same evidence-only shape as write_digest_sidecar: the store's message
        # can quote a signed URL or a credential.
        # conformance: ignore[L004] exc_info would log that message, and the credential with it.
        logger.warning(
            "Could not remove the integrity sidecar of key '%s' before "
            "overwriting it (%s from %s: %s, http_status=%s, provider_code=%s): "
            "if this upload is interrupted before its new sidecar is written, "
            "the old digest will not match the new object",
            key,
            type(exc).__name__,
            type(cause).__name__,
            failure.kind.value,
            failure.http_status,
            failure.provider_code,
        )


def check_transfer_size(
    op: str,
    key: str,
    *,
    expected: int,
    actual: int,
    local_path: str | Path | None = None,
) -> None:
    """Assert a transfer moved exactly *expected* bytes.

    A shortfall means the transfer ended early without the underlying client
    raising — a truncated stream, a completion the backend recorded partially,
    or an object the store silently dropped. That is a dependency-level
    failure rather than a data defect: the source is presumed fine and the
    operation is worth retrying, so it raises the retryable
    :class:`~application_sdk.storage.errors.StorageError`.

    Raises:
        StorageError: If *actual* differs from *expected*.
    """
    if actual == expected:
        return
    from application_sdk.storage.errors import StorageError  # noqa: PLC0415

    where = f" (local_path={local_path})" if local_path is not None else ""
    raise StorageError(
        f"Incomplete {op} for key '{key}'{where}: expected {expected} bytes, "
        f"transferred {actual}. The transfer ended early — the object in the "
        f"store and the local copy do not agree on length.",
        key=key,
    )


def check_transfer_digest(
    op: str,
    key: str,
    *,
    expected: str,
    actual: str,
    local_path: str | Path | None = None,
) -> None:
    """Assert transferred content hashes to the digest its producer recorded.

    Raises:
        StorageIntegrityError: If the digests differ. Non-retryable — a
            byte-stable corrupt object fails identically on every attempt.
    """
    if actual == expected:
        return
    from application_sdk.storage.errors import StorageIntegrityError  # noqa: PLC0415

    raise StorageIntegrityError(
        f"Corrupt artifact detected on {op} of '{key}': content hashes to "
        f"{actual} but the digest recorded alongside it is {expected}. The "
        f"object in the store is not the object that was uploaded — it has "
        f"been rewritten, partially restored, or its upload completed only in "
        f"part. Retrying this step cannot help: the same bytes come back every "
        f"time. Re-run the step that produced '{key}'.",
        key=key,
        local_path=str(local_path) if local_path is not None else None,
        check="digest",
        expectation=expected,
        observed=actual,
    )


def check_local_file_stable(
    key: str,
    local_path: str | Path,
    *,
    declared_size: int,
    bytes_read: int,
) -> None:
    """Assert the local file did not shrink while it was being uploaded.

    *declared_size* is the size stat'd before the read began; *bytes_read* is
    what the upload pass actually consumed. Fewer bytes than declared means the
    file was truncated under the reader, so the object now in the store is a
    prefix of the artifact the caller asked to upload — exactly the partial
    file this validation exists to stop propagating.

    More bytes than declared is not an error: the reader consumed to EOF, so
    the uploaded object is a complete, self-consistent snapshot that is simply
    newer than the caller's stat (an actively-appended log file does this).

    Raises:
        StorageIntegrityError: If the file shrank mid-upload.
    """
    if bytes_read >= declared_size:
        return
    from application_sdk.storage.errors import StorageIntegrityError  # noqa: PLC0415

    raise StorageIntegrityError(
        f"Local file '{local_path}' shrank while it was being uploaded to "
        f"'{key}': {declared_size} bytes at open, {bytes_read} bytes read. The "
        f"object now in the store is a truncated prefix of the intended "
        f"artifact. Re-run the step that produced the file.",
        key=key,
        local_path=str(local_path),
        check="local_size",
        expectation=f"{declared_size} bytes",
        observed=f"{bytes_read} bytes",
    )
