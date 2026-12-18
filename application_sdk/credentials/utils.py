"""Credential parsing utilities."""

import base64
import hashlib
import ntpath
import os
import shutil
import stat
import tempfile
import threading
import warnings
from typing import Literal, overload

import msgspec
from pydantic import BaseModel

from application_sdk import _deprecation, constants
from application_sdk._context_errors import ObjectStoreNotConfiguredError
from application_sdk._install import api_only_install, worker_only_missing
from application_sdk._logging import get_logger
from application_sdk._runtime.offload import run_in_thread
from application_sdk._storage_keys import (
    UnsafeRelativeKeyError,
    has_unsafe_segment,
    require_safe_relative_key,
)
from application_sdk.constants import DEPLOYMENT_OBJECT_STORE_NAME
from application_sdk.credentials.extra import (  # re-exported; ships in the api distribution
    parse_credentials_extra,
)

__all__ = [
    "credential_dir",
    "CredentialDir",
    "OBJECT_STORE_PREFIX",
    "parse_credentials_extra",
    "resolve_credential_file",
]


logger = get_logger(__name__)

#: Prefix on credential field values that indicates the referenced file lives
#: in the customer's DEPLOYMENT Dapr object store binding (configured during
#: SDR setup). Non-secret companion files, and sensitive files that the
#: customer's secret store cannot hold — see ``resolve_credential_file``.
OBJECT_STORE_PREFIX = "objectstore://"


def _default_credential_file_dir() -> str:
    """``<TEMPORARY_PATH>/credential_files``, read when called.

    Read from ``constants`` on every call, not bound at import, so a test
    that redirects ``TEMPORARY_PATH`` also moves the credential files.
    """
    return os.path.join(constants.TEMPORARY_PATH, "credential_files")


#: Only :func:`credential_dir` holds this, so only it can make a CredentialDir.
_ISSUED = object()

#: Paths :func:`credential_dir` made in this process and nothing has removed
#: yet. A CredentialDir is honoured only if its path is here, so a forged one
#: (``str.__new__``) around any other path — a shared directory, a symlink —
#: is refused without relying on platform permission bits.
_issued_dirs: set[str] = set()
_issued_dirs_lock = threading.Lock()


def _forget_credential_dir(path: str) -> None:
    """Drop *path* from the issued set once its directory has been removed.

    Called by every scope that removes a credential directory, so a later
    directory recreated at the same path is never mistaken for the SDK's.
    """
    with _issued_dirs_lock:
        _issued_dirs.discard(path)


class CredentialDir(str):
    """A private directory for credential files, made by :func:`credential_dir`.

    A ``str`` (its path), so it works anywhere a path does: ``os.path.join``,
    a client's config. The type
    is what tells :func:`resolve_credential_file` the directory is the SDK's
    own owner-only directory, so files go straight into it.

    Not constructible directly: ``CredentialDir("/tmp/shared")`` raises
    ``TypeError``. Use :func:`credential_dir`.
    """

    __slots__ = ()

    def __new__(cls, path: str, *, _issued_by: object = None) -> "CredentialDir":
        if _issued_by is not _ISSUED:
            # conformance: ignore[E012] constructing the type directly is a programming error, which TypeError signals for any constructor misuse; no run or source is involved
            raise TypeError(
                "CredentialDir is made by credential_dir(), not constructed directly"
            )
        return super().__new__(cls, path)


def credential_dir(base_dir: str | None = None) -> CredentialDir:
    """Create a private directory for credential files and return it.

    The directory is new, owner-only (0700), and unique to this call, so no
    other connection's files can land in it and other OS users can't read
    it. It is not hidden from code running as the same OS user (another
    connection in the same worker process can open it); that needs OS-level
    isolation. It is removed for you: inside a
    handler call, when the handler returns; inside a task, by
    ``cleanup_files`` when the run completes. Anywhere else (a script) the
    caller removes it.

    Pass it as ``dest_dir`` to :func:`resolve_credential_file` to put several
    files side by side — for example a client PSE and its ``cred_v2`` file,
    which SAP CommonCryptoLib reads from one ``SECUDIR``. Hand the directory
    to the library per connection; a process-wide setting such as an
    environment variable is shared by every overlapping connection, so it
    needs a lock held until the library has read the files::

        secudir = credential_dir()
        await resolve_credential_file(pse, "SAPSNCS.pse", secudir, raise_on_error=True)
        await resolve_credential_file(cred, "cred_v2", secudir, raise_on_error=True)

    Args:
        base_dir: Where to create the directory. Defaults to
            ``<TEMPORARY_PATH>/credential_files``.

    Returns:
        The new directory's path, as a :class:`CredentialDir`.
    """
    base = base_dir if base_dir is not None else _default_credential_file_dir()
    os.makedirs(base, exist_ok=True)
    path = tempfile.mkdtemp(prefix="cred-", dir=base)
    with _issued_dirs_lock:
        _issued_dirs.add(path)
    _track_call_dir(path)
    return CredentialDir(path, _issued_by=_ISSUED)


@overload
async def resolve_credential_file(
    value: str | None,
    filename: str,
    dest_dir: CredentialDir | str | None = ...,
    *,
    raise_on_error: Literal[True],
) -> str: ...


@overload
async def resolve_credential_file(
    value: str | None,
    filename: str,
    dest_dir: CredentialDir | str | None = ...,
    *,
    raise_on_error: bool | None = ...,
) -> str | None: ...


async def resolve_credential_file(
    value: str | None,
    filename: str,
    dest_dir: CredentialDir | str | None = None,
    *,
    raise_on_error: bool | None = None,
) -> str | None:
    """Resolve a credential-payload file field to a local file path.

    A "credential payload" in Atlan can carry both true secrets (passwords,
    keytabs, private keys) and non-secret companion files (krb5.conf, public
    CA certificates, kerberos realm configuration) that the connector also
    needs at runtime. This helper picks the right delivery mechanism for each
    file based on the format of ``value``.

    Three input formats are accepted, in priority order:

    1. **Atlan object-store reference** (file uploaded via the UI file picker):
       ``{"key": "workflow_file_upload/...", "rawName": "...", "extension": "..."}``
       The file was uploaded through the Atlan UI to Atlan's Dapr-backed
       upload object store. Used for both secrets (small keytabs) and
       non-secret companion files when the customer is happy to push the
       file through Atlan's hosted upload pipe.

    2. **Customer object-store path** (``objectstore://<key>``):
       e.g. ``"objectstore://kerberos/krb5.conf"``. The file already lives
       in the customer's own bucket — the same one wired up as their
       ``DEPLOYMENT_OBJECT_STORE_NAME`` Dapr binding during SDR setup. The
       SDK streams it down via that existing binding at activity runtime.

       The usual case is a **non-secret companion file** that rides
       alongside a true credential — e.g. a Kerberos krb5.conf or a
       publicly-signed CA certificate. These files don't need
       secret-manager-grade controls, but they also don't need to be
       transferred through Atlan's infrastructure when the customer
       already has a perfectly good object store in their environment.

       Concrete benefits: no file-size ceiling (obstore streams chunks to
       disk), no new credentials to manage (binding auth is already
       configured), and the file content never traverses Atlan — only the
       path string does.

       Sensitive files (keytabs, private keys, wallets) go in the
       secret-store branch (#3 below) by default, so they get
       secret-manager controls (audit, rotation, break-glass). This
       branch is also accepted for them when the secret store can't hold
       the file: it exceeds the secret manager's value-size cap, or the
       customer's security policy keeps such files out of it. The
       customer then restricts access to that path in their bucket. This
       matches the SDR guide's "Configure file inputs for workflow
       execution". Passwords stay in the secret store.

    3. **Base64-encoded file content** (raw string, no prefix):
       ``"BQIAAAABAAoASElWRS5MT0NBTA..."``. Used for **true secrets** — the
       customer base64-encodes the file, stores it as a value in their
       secret manager (AWS Secrets Manager / Azure Key Vault / GCP Secret
       Manager / K8s Secret), and the credential vault resolves the
       reference via ``SecretStore.get_credentials()`` + Dapr at activity
       runtime. The SDK sees the resolved base64 content here and decodes
       it to disk. Bounded by the customer secret manager's value-size cap
       (typically 1–64 KB depending on provider).

    Args:
        value:    Raw credential field value — JSON object-store reference,
                  an ``objectstore://`` prefixed key, or a raw base64-encoded
                  string. Empty or whitespace-only means the field was
                  not supplied.
        filename: Destination filename (e.g. ``"keytab.keytab"``,
                  ``"krb5.conf"``, ``"ca_cert.pem"``), for every branch.
        dest_dir: Where the file goes. Every file lands in a private,
                  owner-only (0700) directory, so two connections resolving
                  the same ``filename`` never share a path:

                  * ``None`` (default): a new directory from
                    :func:`credential_dir`, holding just this file.
                  * A :class:`CredentialDir`: the file goes straight into it,
                    so several files can sit side by side. A second file of
                    the same name in it raises ``FileExistsError``, also when
                    two resolutions of the name run concurrently. The name is
                    reserved (an empty 0600 file) while its content arrives.
                  * A plain ``str`` (deprecated): a new private directory is
                    created *inside* it, as ``credential_dir(dest_dir)``
                    would. Emits a ``DeprecationWarning``; removed in v4.0.

        raise_on_error: ``True`` to raise on failure, ``False`` to return
                  ``None``. ``None`` (the default) behaves as ``False`` and
                  emits a ``DeprecationWarning``; the default flips to
                  ``True`` in v4.0. A ``None`` for "resolution failed" is
                  indistinguishable from "no file configured", which is how
                  a failed CA-cert download became a connection with no
                  truststore.

    Returns:
        Path to the resolved file on disk, ``<private dir>/<filename>``, for
        every branch. Without a
        :class:`CredentialDir`, it is a different path on every call. The
        file is owner-only (0600) and appears at that path complete, never
        half-written. Inside a handler call the directory is removed when the
        handler returns; inside a task, ``cleanup_files`` removes it when the
        run completes; anywhere else, the caller owns it. ``None`` if
        ``value`` is empty or resolution fails, unless ``raise_on_error`` is
        ``True``.

    Raises:
        CredentialNotFoundError: ``raise_on_error`` and ``value`` is empty or
            whitespace only.
        CredentialParseError: ``raise_on_error`` and ``value`` is an invalid
            ``objectstore://`` key or not valid base64, or ``filename`` is not
            a bare file name (it has a path separator or a NUL, or is ``.``/``..``).
            For an Atlan upload reference, a bad ``filename`` raises in
            either mode.
        FileExistsError: ``raise_on_error`` and ``dest_dir`` is a
            :class:`CredentialDir` that already holds ``filename``.
        PermissionError: ``raise_on_error`` and ``dest_dir`` is a
            :class:`CredentialDir` that :func:`credential_dir` did not make
            in this process, or whose directory has already been removed
            (for example one forged around a shared path).
        Exception: Failures resolving an Atlan upload reference (a missing
            ``key``, the download, ``FileExistsError``, ``PermissionError``)
            propagate in either mode, as download failures always have; with ``raise_on_error``,
            failures downloading from the customer object store or writing
            the file propagate too, with their own types.
    """
    if raise_on_error is None:
        _deprecation.warn_deprecated(
            "resolve_credential_file() without raise_on_error",
            "raise_on_error=True for a typed error (or raise_on_error=False to "
            "keep None)",
            "4.0.0",
            note="it returns None for a failed resolution as well as an empty "
            "value; the None default goes and raise_on_error=True becomes the "
            "default",
        )
    if dest_dir is not None and not isinstance(dest_dir, CredentialDir):
        warnings.warn(
            "resolve_credential_file() with a plain-string dest_dir is "
            "deprecated: the file goes into a new private directory inside "
            "it, not into dest_dir itself. Omit dest_dir, or pass a "
            "credential_dir() to put several files in one directory — "
            "plain strings are rejected in v4.0.0.",
            DeprecationWarning,
            stacklevel=2,
        )

    if not value or not value.strip():
        if raise_on_error:
            from application_sdk.credentials.errors import (  # noqa: PLC0415 — circular: credentials/__init__.py loads sibling modules
                CredentialNotFoundError,
            )

            raise CredentialNotFoundError(filename)
        return None

    # 1. Atlan upload object store — JSON reference from the UI file picker.
    #    Failures here have always propagated, in both modes.
    if _is_upload_reference(value):
        return await _resolve_upload_reference(value, filename, dest_dir)

    try:
        return await _resolve_credential_file_content(value.strip(), filename, dest_dir)
    # conformance: ignore[E004] re-raised unchanged under raise_on_error; otherwise the legacy None contract, logged with the cause
    except Exception:
        if raise_on_error:
            raise
        logger.error(
            "Failed to resolve credential file: filename=%s", filename, exc_info=True
        )
        return None


async def download_file_from_upload_response(
    response: dict | str | BaseModel,
) -> str:
    """Download a file that was uploaded via the /file endpoint.

    Takes the upload response returned by the file upload endpoint (or its
    dict/JSON representation) and downloads the file for processing in
    workflows or activities.

    The file is named after the last segment of the upload key
    (``<id>.<ext>``) and lands in an owner-only (0700) directory. Inside a
    task, that directory is the run's own for this upload: every attempt of
    the run gets the same path, so a retry on the same worker (or on a
    filesystem the workers share) resumes an interrupted download, and ``cleanup_files`` removes it when the run completes. If another OS user
    could rename the directory's base or one of its ancestors, a warning is
    logged and the call gets its own directory instead, so a retry does not
    resume. Inside a handler
    call, the directory is unique to the call and removed when the handler
    returns. Anywhere else (a script) it is unique to the call and the caller
    removes it. Use the file within that scope; do not hand the path to a
    later run.

    Args:
        response: The upload response containing the object store key. Can be
            a dict, a JSON string, or any pydantic model with a ``key`` field —
            :class:`application_sdk.handler.contracts.FileUploadResponse` (what
            the handler's ``POST /workflows/v1/file`` returns) or the deprecated
            ``application_sdk.server.fastapi.models.FileUploadResponse``.

    Returns:
        The local file path where the file was downloaded,
        ``<private dir>/<last segment of key>``.

    Raises:
        ValueError: If the input is a string that isn't valid JSON, or if
            the ``key`` field is missing from the response.
    """
    key = _upload_response_key(response)
    # Not os.path.join(TEMPORARY_PATH, key): no run's cleanup reached that
    # shared path, and a key with dot segments could leave TEMPORARY_PATH
    # (FND-5624, the gap FND-5453 left).
    return await _download_upload_for_caller(key)


def _upload_response_key(response: dict | str | BaseModel) -> str:
    """The object-store key in an upload response, validated.

    Raises:
        JsonParseError: *response* is a string that isn't valid JSON.
        ResponseKeyMissingError: The response has no (or an empty) ``key``.
        ResponseTypeError: *response* is not a dict, JSON string, or a model
            with a ``key`` field.
    """
    if isinstance(response, str):
        try:
            response = msgspec.json.decode(response)
        except msgspec.DecodeError as e:
            from application_sdk.common.errors import JsonParseError  # noqa: PLC0415

            raise JsonParseError(cause=e) from e

    if isinstance(response, BaseModel):
        # Read the declared field, not getattr: a model without one is a type
        # error, not a model whose key happens to be missing.
        if "key" not in type(response).model_fields:
            from application_sdk.common.errors import ResponseTypeError  # noqa: PLC0415

            raise ResponseTypeError(
                message=f"Unsupported response type: {type(response).__name__}"
            )
        key = getattr(response, "key")  # BaseModel declares no ``key``; checked above
        # handler.contracts.FileUploadResponse defaults ``key`` to "": an unset
        # key is a missing key, not a request to download the temp directory.
        if not key:
            from application_sdk.common.errors import (  # noqa: PLC0415
                ResponseKeyMissingError,
            )

            raise ResponseKeyMissingError()
    elif isinstance(response, dict):
        # Same rule as the model branch: the dict/JSON form of a handler
        # response with no key carries ``"key": ""``.
        if not response.get("key"):
            from application_sdk.common.errors import (  # noqa: PLC0415
                ResponseKeyMissingError,
            )

            raise ResponseKeyMissingError()
        key = response["key"]
    else:
        from application_sdk.common.errors import ResponseTypeError  # noqa: PLC0415

        raise ResponseTypeError(
            message=f"Unsupported response type: {type(response).__name__}"
        )

    return key


async def _download_upload(key: str, local_path: str) -> None:
    """Download the uploaded file at *key* to *local_path*.

    Raises:
        ObjectStoreNotConfiguredError: On an api-only install, which has no
            object store to read from.
    """
    try:
        from application_sdk.storage.ops import (  # noqa: PLC0415 — lazy: storage.ops imports obstore (heavy Rust ext) at module load, and this module sits on the workflow-sandbox import chain (credentials → here); pinned by the preflight gate's import-hygiene test
            download_file_chunked,
        )
    except ModuleNotFoundError as exc:
        if not worker_only_missing(exc):
            raise
        # api-only install (the API host): there is no object store to read from.
        raise ObjectStoreNotConfiguredError() from exc

    # Chunk large uploads (user-supplied files are uncapped) so a big artifact
    # survives slow egress; small files still stream in a single GET. (BLDX-1513)
    await download_file_chunked(
        key=key,
        local_path=local_path,
    )


def _is_upload_reference(value: str) -> bool:
    """Whether *value* is an Atlan upload-store reference (JSON with a file key)."""
    try:
        parsed = msgspec.json.decode(value)
    # conformance: ignore[E002] value isn't a JSON file-reference; the caller falls through to the objectstore:// check
    except (msgspec.DecodeError, TypeError):
        return False
    return isinstance(parsed, dict) and ("key" in parsed or "fileKey" in parsed)


async def _resolve_upload_reference(
    value: str, filename: str, dest_dir: CredentialDir | str | None
) -> str:
    """Download an Atlan upload reference into this call's private directory.

    The same lifecycle as the other two branches: the file lands at
    ``<private dir>/<filename>``, owner-only, and the directory is tracked for
    removal. Downloading to the upload key's own path under
    ``TEMPORARY_PATH`` instead left every run's keytab in one shared,
    world-readable place that no cleanup reached.

    Raises:
        CredentialParseError: ``filename`` is not a bare file name.
        JsonParseError, ResponseKeyMissingError: *value* has no usable ``key``.
    """
    key = _upload_response_key(value)
    _require_bare_filename(filename)
    file_path = await _download_upload_into_private_dir(key, filename, dest_dir)
    logger.info(
        "Resolved credential file from upload store: key=%s path=%s",
        key,
        file_path,
    )
    return file_path


async def _download_upload_into_private_dir(
    key: str, filename: str, dest_dir: CredentialDir | str | None = None
) -> str:
    """Download the upload at *key* to ``<private dir>/<filename>``.

    The directory is this call's own (or the caller's :class:`CredentialDir`),
    owner-only, and tracked for removal by the enclosing handler call or run,
    so two runs never share the file and it does not outlive its run. If the
    download fails, whatever this call made is removed before the error
    propagates. *filename* must already be a bare file name.
    """
    call_dir, file_path, owned = await _claim_file_path(dest_dir, filename)
    try:
        # download_file_chunked stages into an owner-only (0600) part file and
        # publishes it over the reservation with os.replace, so the file is
        # owner-only and never partial.
        await _download_upload(key, file_path)
    except BaseException:
        await run_in_thread(_discard, call_dir, file_path, owned)
        raise
    return file_path


async def _download_upload_for_caller(key: str) -> str:
    """Download the upload at *key* for ``download_file_from_upload_response``.

    Inside a task the file goes into one directory per (run, key), so a retry
    of the run lands on the same path and ``download_file_chunked`` resumes
    the chunks an interrupted attempt already wrote, when the retry runs on
    the same worker (or the path is on a filesystem the workers share); on
    another worker it starts afresh. Anywhere else (a handler
    call, a script) there is no retry to resume, so the call gets its own
    directory, as :func:`resolve_credential_file` does.
    """
    name = _upload_file_name(key)
    run = _current_run()
    if run is None:
        return await _download_upload_into_private_dir(key, name)
    base = await run_in_thread(_safe_run_upload_base)
    if base is None:
        # The base or an ancestor is one another OS user could rename, so a
        # predictable directory in it could be swapped for a symlink. Fall
        # back to a per-call directory under the system temp dir: the file
        # is still private and cleaned up; only cross-attempt resume is lost.
        return await _download_upload_into_private_dir(key, name, tempfile.gettempdir())
    upload_dir = _run_upload_dir_path(base, run, key)
    # Registered before it exists, so a cancellation while it is being made
    # cannot strand it: cleanup skips a path that is not there. Idempotent:
    # every attempt registers the same directory with the run, whose cleanup
    # (or this worker's sweeper) removes it.
    _track_call_dir(upload_dir)
    await run_in_thread(_make_run_upload_dir, upload_dir)
    file_path = os.path.join(upload_dir, name)
    # A failed download keeps the directory: its part file and checkpoint are
    # what the next attempt resumes from. Concurrent attempts on this worker
    # are serialised by download_file_chunked's per-path lock.
    await _download_upload(key, file_path)
    return file_path


def _current_run() -> tuple[str, str] | None:
    """``(workflow_id, run_id)`` of the task this call runs in, or ``None``
    in a handler call, a script, or on an api-only install."""
    from application_sdk._context_errors import (  # noqa: PLC0415 — lazy: keeps the module-level import list unchanged for the api distribution
        AppContextError,
    )
    from application_sdk.handler.context import (  # noqa: PLC0415 — lazy: the handler package is not needed to import this module
        get_handler_context,
    )

    if get_handler_context() is not None:
        return None
    try:
        from application_sdk.execution._temporal.run_scope import (  # noqa: PLC0415 — lazy: worker-only module, absent from the api distribution
            _current_run_key,
        )
    # conformance: ignore[E008] api-only install (the API host): it has no tasks, so there is no run
    except ModuleNotFoundError:
        if not api_only_install():
            raise
        return None
    try:
        return _current_run_key()
    # conformance: ignore[E002] not inside a task: the caller gets a per-call directory instead
    except AppContextError:
        return None


def _run_upload_dir_path(base: str, run: tuple[str, str], key: str) -> str:
    """The directory for *key* in *run* under *base*: named by a digest of
    both, so every attempt of the run finds the same directory and no other
    run or upload shares it."""
    digest = hashlib.sha256("\0".join((*run, key)).encode()).hexdigest()[:32]
    return os.path.join(base, f"upload-{digest}")


#: Bases already reported unsafe in this process, so the warning is logged
#: once per base rather than once per download.
_warned_unsafe_bases: set[str] = set()


def _safe_run_upload_base() -> str | None:
    """The resolved credential base, if no other OS user can rename it or
    any directory above it; else ``None`` (logged once per base).

    The run directory's name is predictable, so the whole chain matters: a
    user who could rename the base or an ancestor could swap in a symlink
    after any check on the path below it. The base is resolved once and
    every later operation uses that real path, so a symlink in the
    configured path cannot be swapped either. The base is the SDK's own, so
    group or world write on one this user owns is removed. Ancestors are
    safe when owned by this user or root and not world-writable without the
    sticky bit (``/tmp``). Group write is not counted, so a group-0 layout
    still passes.
    """
    configured = _default_credential_file_dir()
    os.makedirs(configured, exist_ok=True)
    base = os.path.realpath(configured)
    unsafe = _unsafe_ancestor(base)
    if unsafe is None:
        base_mode = os.lstat(base).st_mode
        if base_mode & 0o022:
            os.chmod(base, stat.S_IMODE(base_mode) & ~0o022)
        return base
    if base not in _warned_unsafe_bases:
        _warned_unsafe_bases.add(base)
        logger.warning(
            "Upload base is in a directory another OS user can rename; "
            "downloads use a per-call directory and a retry will not resume: "
            "base=%s directory=%s",
            base,
            unsafe,
        )
    return None


def _unsafe_ancestor(base: str) -> str | None:
    """The first directory from *base* up that another OS user could rename
    entries in, or ``None`` if there is none. *base* itself must be this
    user's own directory."""
    if not hasattr(os, "getuid"):
        return None  # Windows: no POSIX owners or modes to check
    uid = os.getuid()
    st = os.lstat(base)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != uid:
        return base
    path = os.path.dirname(base)
    while True:
        st = os.lstat(path)
        world_writable = st.st_mode & 0o002 and not st.st_mode & stat.S_ISVTX
        if st.st_uid not in (uid, 0) or world_writable:
            return path
        parent = os.path.dirname(path)
        if parent == path:
            return None
        path = parent


def _make_run_upload_dir(path: str) -> None:
    """Create the owner-only directory *path* if absent. Its base has been
    checked by :func:`_safe_run_upload_base`.

    Raises:
        PermissionError: *path* exists but is not a directory this OS user
            owns (a symlink, a file, or another user's).
    """
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        st = os.lstat(path)
        foreign = hasattr(os, "getuid") and st.st_uid != os.getuid()
        if not stat.S_ISDIR(st.st_mode) or foreign:
            raise PermissionError(
                "Upload directory exists but is not this user's own directory"
            ) from None


def _upload_file_name(key: str) -> str:
    """The local file name for the upload at *key*: its last segment.

    The upload route names the object ``<uuid>.<ext>``, so this keeps the
    extension that readers such as CSV loaders key on. A key whose last
    segment is not a bare name (empty, a dot segment) gets a fixed name
    instead: the directory is private to this call, so any name is safe.
    """
    name = key.replace("\\", "/").rsplit("/", 1)[-1]
    return name if _is_bare_filename(name) else "upload"


async def _resolve_credential_file_content(
    stripped: str, filename: str, dest_dir: CredentialDir | str | None
) -> str:
    """Resolve an ``objectstore://`` key or base64 content to a local path.

    Raises:
        CredentialParseError: An invalid ``objectstore://`` key, a
            ``filename`` that is not a bare file name, or content that is not
            valid base64.
    """
    from application_sdk.credentials.errors import (  # noqa: PLC0415 — circular: credentials/__init__.py loads sibling modules
        CredentialParseError,
    )

    _require_bare_filename(filename)

    # 2. Customer's DEPLOYMENT object store — explicit objectstore:// prefix.
    #    Non-secret companion files (krb5.conf, public CA certs), and
    #    sensitive files the secret store can't hold. See
    #    resolve_credential_file's docstring.
    if stripped.startswith(OBJECT_STORE_PREFIX):
        key = stripped[len(OBJECT_STORE_PREFIX) :]
        # Reject absolute keys, rooted or drive-qualified (normalize_key would
        # silently drop the root or the drive and read a different object),
        # and, judged after normalising as every caller-supplied key is,
        # empty keys, dot segments and NUL. ntpath, not os.path: a drive is
        # refused on every platform, not only on Windows workers.
        try:
            require_safe_relative_key(key, field="objectstore_key")
            valid_key = (
                not key.startswith(("/", "\\")) and not ntpath.splitdrive(key)[0]
            )
        except UnsafeRelativeKeyError:
            valid_key = False
        if not valid_key:
            raise CredentialParseError(
                "Invalid object store key for credential file (empty, "
                "absolute, or contains '.' or '..')",
                credential_name=filename,
            )
        try:
            from application_sdk.infrastructure.context import (  # noqa: PLC0415 — lazy: worker-only module; this module ships in the api distribution
                get_infrastructure,
            )
            from application_sdk.storage.binding import (  # noqa: PLC0415 — lazy: storage imports obstore (heavy Rust ext) at module load, and this module sits on the workflow-sandbox import chain (credentials package init); pinned by the preflight gate's import-hygiene test
                create_store_from_binding,
            )
            from application_sdk.storage.ops import (  # noqa: PLC0415 — lazy: same reason as the binding import above
                download_file,
            )
        # conformance: ignore[E008] api-only install fallback: re-raised as a typed ObjectStoreNotConfiguredError, never hidden
        except ModuleNotFoundError as exc:
            if not worker_only_missing(exc):
                raise
            # api-only install (the API host): no object store to resolve from.
            raise ObjectStoreNotConfiguredError() from exc

        # Reuse the deployment store startup built from the same binding
        # (with its fetched secrets); build one only outside a started app.
        infra = get_infrastructure()
        if infra is not None and infra.storage is not None:
            store = infra.storage
        else:
            store = create_store_from_binding(DEPLOYMENT_OBJECT_STORE_NAME)
        call_dir, file_path, owned = await _claim_file_path(dest_dir, filename)
        try:
            # download_file stages into an mkstemp (0600) file and publishes
            # it over the reservation with os.replace, so the file is
            # owner-only and never partial.
            await download_file(key, local_path=file_path, store=store)
        except BaseException:
            await run_in_thread(_discard, call_dir, file_path, owned)
            raise
        logger.info(
            "Resolved credential file from customer object store: key=%s path=%s",
            key,
            file_path,
        )
        return file_path

    # 3. Base64-encoded file content — decode and write to disk
    try:
        decoded_bytes = base64.b64decode(stripped, validate=True)
    except ValueError as exc:
        raise CredentialParseError(
            "Credential file content is not valid base64",
            credential_name=filename,
            cause=exc,
        ) from exc
    call_dir, file_path, owned = await _claim_file_path(dest_dir, filename)
    try:
        _write_owner_only(call_dir, file_path, decoded_bytes)
    except BaseException:
        await run_in_thread(_discard, call_dir, file_path, owned)
        raise
    logger.info(
        "Resolved credential file from base64 content: path=%s filename=%s",
        file_path,
        filename,
    )
    return file_path


def _require_bare_filename(filename: str) -> None:
    """Refuse a *filename* that is a path.

    The file must land inside this call's own directory: a separator or a
    dot segment would write it beside, or above, where cleanup looks.

    Raises:
        CredentialParseError: *filename* is empty, ``.``/``..``, or has a
            path separator.
    """
    if not _is_bare_filename(filename):
        from application_sdk.credentials.errors import (  # noqa: PLC0415 — circular: credentials/__init__.py loads sibling modules
            CredentialParseError,
        )

        raise CredentialParseError(
            "Invalid credential file name (empty, '.', '..', or contains a "
            "path separator)",
            credential_name=filename,
        )


def _is_bare_filename(filename: str) -> bool:
    """Whether *filename* names a file, not a path: no separator, no dot
    segment, and no NUL (which no filesystem accepts in a name)."""
    if not filename or has_unsafe_segment(filename):
        return False
    separators = {"/", os.sep} | ({os.altsep} if os.altsep else set())
    return not any(sep in filename for sep in separators)


def _call_dir_for(dest_dir: CredentialDir | str | None) -> tuple[str, bool]:
    """The private directory this call writes into, and whether it made it.

    A :class:`CredentialDir` is used as is, provided :func:`credential_dir`
    issued it in this process and it has not been removed (its scope removes
    it). Otherwise a new one is made — under the default base, or inside a
    legacy plain-string ``dest_dir`` — and this call removes it again if the
    write fails.

    Raises:
        PermissionError: A CredentialDir that was not issued here, or whose
            directory has already been removed.
    """
    if isinstance(dest_dir, CredentialDir):
        with _issued_dirs_lock:
            issued = str(dest_dir) in _issued_dirs
        if not issued:
            raise PermissionError(
                "Credential directory was not made by credential_dir() in this "
                "process, or has already been removed"
            )
        return dest_dir, False
    return credential_dir(dest_dir), True


async def _claim_file_path(
    dest_dir: CredentialDir | str | None, filename: str
) -> tuple[str, str, bool]:
    """This call's directory, its reserved ``filename`` in it, and whether
    this call made the directory.

    If the reservation fails, a directory this call made is removed before
    the error propagates: the caller never got a path, so it cannot clean
    up. A caller's :class:`CredentialDir` is left as it is, and so is any
    file already in it.

    Raises:
        FileExistsError: The directory already holds ``filename``.
        PermissionError: ``dest_dir`` is a CredentialDir not issued here.
    """
    call_dir, owned = _call_dir_for(dest_dir)
    try:
        file_path = _reserve_file_path(call_dir, filename)
    except BaseException:
        if owned:
            await run_in_thread(_remove_owned_dir, call_dir)
        raise
    return call_dir, file_path, owned


def _reserve_file_path(call_dir: str, filename: str) -> str:
    """Claim ``call_dir/filename`` atomically, as an empty 0600 file.

    ``O_CREAT | O_EXCL`` makes the claim and the existence check one step, so
    of two concurrent resolutions of one name into a shared
    :class:`CredentialDir`, exactly one gets the path and the other gets
    ``FileExistsError``. Silently replacing the first file is how one
    connection ends up reading another's.
    """
    file_path = os.path.join(call_dir, filename)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(file_path, flags, 0o600)
    except FileExistsError as exc:
        raise FileExistsError(
            f"Credential directory already holds a file named {filename!r}"
        ) from exc
    os.close(fd)
    return file_path


def _discard(call_dir: str, file_path: str, owned: bool) -> None:
    """Undo a failed resolution: its whole directory if this call made it,
    else just the name it reserved in the caller's directory."""
    if owned:
        _remove_owned_dir(call_dir)
    elif os.path.lexists(file_path):
        os.remove(file_path)


def _remove_owned_dir(call_dir: str) -> None:
    """Remove a directory this call made, and forget it once it is gone."""
    shutil.rmtree(call_dir, ignore_errors=True)
    if not os.path.lexists(call_dir):
        _forget_credential_dir(call_dir)


def _write_owner_only(call_dir: str, file_path: str, data: bytes) -> None:
    """Write *data* to *file_path* in *call_dir* as an owner-only (0600) file.

    The bytes go to a ``mkstemp`` temp file (``O_EXCL``, 0600) first and are
    published over the reservation with ``os.replace``, so *file_path* never
    holds a partial file. The temp file is removed if the write fails.
    """
    fd, tmp_path = tempfile.mkstemp(dir=call_dir, prefix=".", suffix=".partial")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp_path, file_path)
    except BaseException:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def _track_call_dir(call_dir: str) -> None:
    """Register *call_dir* with whatever scope will remove it.

    The narrowest scope wins. Inside a handler call (HTTP, SDR, the preflight
    gate) the handler context removes it when the handler returns. Otherwise,
    inside a task, the run does, via ``cleanup_files``: the registry and the
    task-context probe live in ``execution._temporal.run_scope``, which this
    module reaches only from inside a call. Elsewhere (scripts) the caller
    owns it.
    """
    from application_sdk._context_errors import (  # noqa: PLC0415 — lazy: keeps the module-level import list unchanged for the api distribution
        AppContextError,
    )
    from application_sdk.handler.context import (  # noqa: PLC0415 — lazy: the handler package is not needed to import this module
        get_handler_context,
    )

    handler_ctx = get_handler_context()
    if handler_ctx is not None:
        handler_ctx._track_credential_dir(call_dir, _forget_credential_dir)
        return

    try:
        from application_sdk.execution._temporal.run_scope import (  # noqa: PLC0415 — lazy: worker-only module, absent from the api distribution
            _track_credential_dir,
        )
    # conformance: ignore[E008] api-only install (the API host): it has no tasks, so there is no run to track the directory for
    except ModuleNotFoundError:
        if not api_only_install():
            raise
        return
    try:
        _track_credential_dir(call_dir, _forget_credential_dir)
    # conformance: ignore[E002] not inside a task: the caller owns the directory, as documented on resolve_credential_file
    except AppContextError:
        return
