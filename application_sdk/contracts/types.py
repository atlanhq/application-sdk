"""Type definitions for payload-safe contracts.

Provides types and utilities for contracts that stay within Temporal's 2MB payload limit.

Key types:
- FileReference: Reference to externally-stored data
- GitReference: Reference to a Git repository
- ConnectionRef: Typed replacement for connection: dict[str, Any]
- MaxItems: Constraint marker for bounded collections
- BoundedList/BoundedDict: List and dict aliases bounded at 1000 items
- JsonScalar: A single JSON scalar value, for fields that would otherwise be Any
- TreeSelection: Bounded, arbitrary-depth tree-widget selection (nested dicts)
- Lazy: Marker for a FileReference field the interceptor must not auto-download
- AssetArtifact: Marker for a FileReference field whose declaration is a typed model
"""

from __future__ import annotations

import uuid
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, TypeVar

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializationInfo,
    SerializerFunctionWrapHandler,
    model_serializer,
)
from pydantic.alias_generators import to_camel
from typing_extensions import TypeAliasType

from application_sdk import _deprecation
from application_sdk._install import worker_only_missing
from application_sdk.common._listing import safe_list_directory
from application_sdk.contracts.base import (  # re-exported; defined with the contract base
    MaxItems,
)
from application_sdk.contracts.types_errors import RunPrefixRequiredError
from application_sdk.credentials.ref import CredentialRef as _CredentialRef

if TYPE_CHECKING:
    from pyatlan_v9.model.assets import Connection

__all__ = [
    "CONNECTION_QN_MIN_SEGMENTS",
    "AssetArtifact",
    "BoundedDict",
    "BoundedList",
    "ConnectionAttributes",
    "ConnectionRef",
    "CredentialRef",
    "FileReference",
    "GitReference",
    "JsonScalar",
    "Lazy",
    "MaxItems",
    "StorageTier",
    "StoreTarget",
    "TreeSelection",
    "asset_artifact_fields",
    "asset_artifact_marker",
    "connection_qualified_name_defect",
]


T = TypeVar("T")
K = TypeVar("K")
V = TypeVar("V")


class StoreTarget(StrEnum):
    """Which object store an operation addresses.

    Atlan deployments come in two shapes and the SDK talks to a different
    store in each:

    * ``DEPLOYMENT`` — the store bound to this deployment
      (``context.storage``).  This is where the activity interceptor
      persists every ``FileReference`` on the task-to-task path, in
      **both** deployment shapes, and materialises every ref whose
      ``store`` is not ``UPSTREAM``.
    * ``UPSTREAM`` — Atlan's own bucket (``context.upstream_storage``),
      configured only in SDR deployments and the destination
      ``App.upload`` / ``App.download`` route to when it is present.
      Falls back to the deployment store when no upstream binding
      exists, mirroring ``App.upload``'s routing.  A ref those two hand
      back from a distinct upstream store carries ``store=UPSTREAM``, and
      the interceptor materialises it from there.

    Pick ``DEPLOYMENT`` to assert something about what the interceptor
    wrote; pick ``UPSTREAM`` to assert something about what the publish
    app will read.
    """

    DEPLOYMENT = "deployment"
    UPSTREAM = "upstream"


class StorageTier(StrEnum):
    """Storage lifecycle tier for a ``FileReference``.

    Controls where the file is stored and whether it is cleaned up automatically
    at the end of a workflow run.

    * ``TRANSIENT``: stored under ``file_refs/`` and deleted by
      ``App.cleanup_storage()`` at the end of every run.  This is the default
      and is appropriate for intermediary files that are only needed between
      tasks.
    * ``RETAINED``: stored under the run-scoped artifacts prefix
      (``artifacts/apps/{app}/workflows/{wf_id}/{run_id}/file_refs/``) and
      **not** deleted by default cleanup.  Use this when you want the file to
      survive the run for post-run investigation.  It can still be removed with
      ``StorageCleanupInput(include_prefix_cleanup=True)``.
    * ``PERSISTENT``: stored under ``persistent-artifacts/`` and never deleted
      by cleanup.  Use this for files that must survive across multiple runs.
    """

    TRANSIENT = "transient"
    RETAINED = "retained"
    PERSISTENT = "persistent"

    # ------------------------------------------------------------------
    # Canonical tier → object-store path helpers
    #
    # These are the *single source of truth* for tier-based path generation.
    # All other modules (storage/reference.py, app/base.py, etc.) delegate
    # here instead of duplicating conditional logic.
    #
    # Adding methods to a StrEnum does NOT affect Temporal serde — the
    # payload converter only uses the string value ("transient" etc.).
    # ------------------------------------------------------------------

    def upload_prefix(self, *, run_prefix: str = "", app_name: str = "") -> str:
        """Return the base object-store prefix for ``App.upload`` at this tier.

        This prefix is used as the destination root when no explicit
        ``storage_path`` is given to :meth:`~application_sdk.app.base.App.upload`.

        * ``TRANSIENT``  → ``file_refs`` (cleaned at end of run)
        * ``RETAINED``   → *run_prefix* — requires *run_prefix*
        * ``PERSISTENT`` → ``persistent-artifacts/apps/{app_name}``
        """
        if self is StorageTier.TRANSIENT:
            return "file_refs"
        if self is StorageTier.RETAINED:
            if not run_prefix:
                raise RunPrefixRequiredError()
            return run_prefix
        # PERSISTENT
        return (
            f"persistent-artifacts/apps/{app_name}"
            if app_name
            else "persistent-artifacts"
        )

    def _make_file_ref_path(
        self, *, suffix: str = "", run_prefix: str = "", app_name: str = ""
    ) -> str:
        """Return a unique single-file object-store key for auto-persisted ``FileReference`` objects.

        * ``TRANSIENT``  → ``file_refs/{uuid}{suffix}``
        * ``RETAINED``   → ``{run_prefix}/file_refs/{uuid}{suffix}``
        * ``PERSISTENT`` → ``persistent-artifacts/apps/{app_name}/file_refs/{uuid}{suffix}``

        .. warning::
            Uses ``uuid.uuid4()`` internally, which is **not** deterministic.
            This method must only be called from within a Temporal **activity**
            (i.e. a ``@task``-decorated function or a utility called from one).
            Calling it from ``@workflow.defn`` code will violate Temporal's
            sandbox non-determinism restrictions.

        Args:
            suffix: File extension including the leading dot (e.g. ``".parquet"``).
            run_prefix: Run-scoped base prefix.  Required for ``RETAINED``.
            app_name: Application name.  Used by ``PERSISTENT``.
        """
        base = self._file_ref_base(run_prefix=run_prefix, app_name=app_name)
        return f"{base}/{uuid.uuid4().hex}{suffix}"

    def _make_file_ref_prefix(self, *, run_prefix: str = "", app_name: str = "") -> str:
        """Return a unique directory prefix for auto-persisted ``FileReference`` directories.

        Identical to :meth:`_make_file_ref_path` with a trailing slash and no
        suffix — used for directory uploads.

        .. warning::
            Uses ``uuid.uuid4()`` internally — **activity-context only**.
            See :meth:`_make_file_ref_path` for details.
        """
        base = self._file_ref_base(run_prefix=run_prefix, app_name=app_name)
        return f"{base}/{uuid.uuid4().hex}/"

    def _file_ref_base(self, *, run_prefix: str = "", app_name: str = "") -> str:
        """Return the base prefix under which ``file_refs/{uid}`` paths are stored.

        ``TRANSIENT`` uses *run_prefix* when one is available so that the
        resulting storage key is tenant-scoped — production deployments
        (Atlan blob-storage gateway) only permit writes under
        ``artifacts/`` and ``persistent-artifacts/``. The activity
        interceptor always supplies *run_prefix* via
        ``persist_file_refs(..., output_path=build_output_path())``, so
        in any real Temporal-driven workflow TRANSIENT refs land at
        ``{run_prefix}/file_refs/{uid}``. The bare-prefix fallback is
        kept for callers that legitimately have no run context (local
        scripts, unit tests, ad-hoc utilities) — those run against
        local stores with no path policy, so the bare prefix is
        harmless there.

        ``RETAINED`` continues to require *run_prefix*: it's a
        contract-level invariant that RETAINED refs must be
        run-scoped because they survive cleanup-at-end-of-run.
        """
        if self is StorageTier.TRANSIENT:
            # Use run-scoped prefix when available; fall back to bare
            # ``file_refs`` for ad-hoc callers without a run context.
            return f"{run_prefix}/file_refs" if run_prefix else "file_refs"
        if self is StorageTier.RETAINED:
            if not run_prefix:
                raise RunPrefixRequiredError()
            return f"{run_prefix}/file_refs"
        # PERSISTENT
        return (
            f"persistent-artifacts/apps/{app_name}/file_refs"
            if app_name
            else "persistent-artifacts/file_refs"
        )


class Lazy:
    """Marker: this FileReference field is NOT auto-materialized before the activity runs.

    Use with ``Annotated`` on any ``FileReference``-bearing field whose data is
    too large to download unconditionally, or that the activity may not always
    need:

        class MyInput(Input):
            heavy_artifact: Annotated[FileReference | None, Lazy()] = None
            light_manifest: FileReference | None = None  # eager (default)

    The marker applies to the whole field, whatever its shape: on a
    ``list[FileReference]``, a ``dict[str, FileReference]`` or a nested model,
    no ref anywhere under the field is downloaded:

        class MyInput(Input):
            per_table: Annotated[list[FileReference], Lazy(), MaxItems(500)]

    Lazy fields are left as durable ``FileReference`` objects in the activity
    input.  Call ``await fetch(ref, store)`` from ``storage.reference`` inside
    the activity to download on demand — the sidecar fast-path means repeated
    calls are cheap if the file is already on disk.
    """

    __slots__ = ()


class AssetArtifact:
    """Marker: this ``FileReference`` field's declaration **is** a typed model.

    Use with ``Annotated`` on a ``FileReference``-bearing field whose artifact is
    Atlas assets written by the SDK itself:

        class ExtractionOutput(Output):
            transformed_files: Annotated[
                list[FileReference], MaxItems(1000), AssetArtifact()
            ] = Field(default_factory=list)

    An artifact declaration normally comes from the app's generated
    ``artifact_schemas.json`` — a hand-authored field map, keyed by field name
    (ADR-0020).  For an Atlas asset artifact that is the wrong instrument, and
    :mod:`application_sdk.validation.sources` already says why: the asset case is
    500+ types and 4000+ properties with diamond inheritance, so *the model
    already is the declaration* and nothing should be authored at all.  The
    generated envelope carries field maps only, so an app asked to declare one of
    these fields can produce nothing better than a partial restatement of
    ``Asset`` — strictly weaker than the check the SDK runs on the same bytes
    elsewhere.

    This marker is what tells the two readers of that declaration apart:

    * :func:`~application_sdk.validation.interceptor.validate_artifacts` builds a
      :class:`~application_sdk.validation.sources.ModelSource` for a marked field
      instead of a
      :class:`~application_sdk.validation.sources.ContractSource`, so the
      hand-off is checked against the full ``pyatlan_v9`` ``Asset`` backbone.
    * :func:`~application_sdk.app._artifact_schema_guard.warn_undeclared_artifact_schemas`
      treats a marked field as declared, so the field it cannot usefully describe
      is not one the app is asked to hand-write — including at v4.0, when a
      missing boundary declaration becomes an error.

    A marked field is therefore *more* strongly checked than a hand-declared one,
    never less: the marker swaps a field map for an executable model, it never
    turns a check off.  A ``ContractSource`` envelope that also exists for a
    marked field is ignored at the boundary — the model wins, because it is the
    stronger of the two and a field cannot have two declarations.

    Marking is not restricted to SDK contracts: a connector whose own contract
    field carries SDK-transformed Atlas assets can mark it and get the same
    check.  What the marker asserts is a fact about the *bytes* — one Atlas
    entity per line, in the nested format ``Asset.validate()`` reads.
    """

    __slots__ = ()

    @staticmethod
    def model() -> type:
        """The typed model this field's records are validated against.

        ``pyatlan_v9``'s ``Asset``, imported here rather than at module scope:
        this module is on the import path of every contract in the SDK, and
        ``pyatlan_v9`` must stay off the import path of an app that never
        touches transformed assets (the same rule
        :func:`application_sdk.storage._app_tasks._warn_on_invalid_transformed_assets`
        follows at the upload boundary).

        Raises:
            ImportError: ``pyatlan_v9`` is not installed.  Both readers treat
                that as the SDK's own failure — a ``validator_broken`` outcome
                that never blocks a hand-off — rather than as a finding against
                the app.
        """
        from pyatlan_v9.model.assets import (  # noqa: PLC0415 — deferred: pyatlan_v9 stays off every contract's import path
            Asset,
        )

        return Asset


def _marker_on_class(contract: type, field: str) -> AssetArtifact | None:
    """One class's own ``model_fields`` entry for *field*, marker or ``None``."""
    model_fields = getattr(contract, "model_fields", None)
    if not isinstance(model_fields, dict):
        return None
    field_info = model_fields.get(field)
    metadata = getattr(field_info, "metadata", None) or ()
    for entry in metadata:
        if isinstance(entry, AssetArtifact):
            return entry
    return None


def asset_artifact_marker(contract: type | None, field: str) -> AssetArtifact | None:
    """The :class:`AssetArtifact` marker on ``contract``'s *field*, or ``None``.

    **One reader, two callers, on purpose.**  The activity interceptor and the
    registration-time guard both act on this answer, and they have to act on the
    *same* answer: a field the guard exempts from hand-declaration but the
    interceptor does not model-validate is a boundary nobody checks at all.  Read
    the same way ``Lazy`` is read in
    :mod:`application_sdk.storage.file_ref_sync` — off the field's
    ``Annotated`` metadata, which is where a contract records facts about a field
    that Pydantic itself has no opinion about.

    **Resolved across the MRO, because one lookup is not enough.**  Pydantic
    carries an inherited field's metadata through unchanged, so a subclass that
    merely *inherits* a marked field answers correctly from its own
    ``model_fields``.  A subclass that **redeclares** it does not: redeclaring
    builds a fresh metadata tuple from the new annotation, and the marker is gone
    from it (measured — ``Redeclare(Base).model_fields[f].metadata == []``).  A
    connector narrowing a type or attaching its own ``Field(...)`` would then have
    silently dropped the declaration: the interceptor would fall back to a
    ``ContractSource`` and the guard would start demanding an envelope again, on a
    field the app was told it could stop declaring.  That is the one shape the
    fleet-wide claim rests on, so it is the one this may not get wrong.

    **A redeclaration therefore cannot unmark a field, deliberately.**  The marker
    asserts a fact about the *bytes* — one Atlas entity per line, written by the
    SDK — and narrowing a Python annotation does not change what wrote them.  A
    subclass that genuinely hands off something else needs a different field, not
    a quieter one.

    Args:
        contract: The model class declaring *field*, or ``None`` for a bare
            reference reached with no owning contract — which carries no
            annotation and therefore no marker.
        field: The field name.

    Returns:
        The marker instance from the most derived class that carries one, or
        ``None`` when no class in the MRO marks the field, the field is absent, or
        *contract* is not a Pydantic model.  Never raises: this sits under two
        advisory paths, neither of which may break a hand-off or a registration.
    """
    if contract is None:
        return None
    # `__mro__` is absent on non-classes; the single-class tuple keeps a stray
    # instance or a plain object answering `None` instead of raising into a
    # hand-off.
    for klass in getattr(contract, "__mro__", (contract,)):
        marker = _marker_on_class(klass, field)
        if marker is not None:
            return marker
    return None


def asset_artifact_fields(contract: type) -> frozenset[str]:
    """Every field on *contract* carrying the :class:`AssetArtifact` marker.

    ``model_fields`` enumerates inherited fields as well as own ones, and each
    name is resolved through :func:`asset_artifact_marker`, so a field marked on
    an SDK base is reported for every subclass — including one that redeclares
    it, where the subclass's own metadata no longer carries the marker.  That is
    what makes a connector's ``MyExtractionOutput(ExtractionOutput)`` exempt
    without the connector restating anything.

    The set form exists for callers that need the whole picture rather than one
    field: the conformance suite's static mirror of this fact is drift-tested
    against it, so the rule that suppresses a review finding and the marker that
    suppresses the runtime warning cannot come to disagree.
    """
    model_fields = getattr(contract, "model_fields", None)
    if not isinstance(model_fields, dict):
        return frozenset()
    return frozenset(
        name
        for name in model_fields
        if asset_artifact_marker(contract, name) is not None
    )


# 1000 matches the contract toolkit's ListField default and TreeSelection's
# per-node limit.
BoundedList = Annotated[list[T], MaxItems(1000)]
"""A list bounded at 1000 items: ``BoundedList[str]``.

Passes the payload-safety check like any ``MaxItems``-bounded list. For another
bound, write ``Annotated[list[T], MaxItems(N)]``."""

BoundedDict = Annotated[dict[K, V], MaxItems(1000)]
"""A dict bounded at 1000 entries: ``BoundedDict[str, int]``.

For another bound, write ``Annotated[dict[K, V], MaxItems(N)]``. See
``BoundedList``."""

JsonScalar = str | int | float | bool | None
"""One JSON scalar value: a string, number, boolean or null.

Use it where a field would otherwise be ``Any`` but only ever holds a single
value, such as a sample cell or a diagnostic detail. Payload safety refuses
``Any``; it accepts ``JsonScalar``, and inside a bounded collection
(``Annotated[dict[str, JsonScalar], MaxItems(N)]``) for a map of such values."""

TreeSelection = TypeAliasType(
    "TreeSelection", Annotated[dict[str, "TreeSelection"], MaxItems(1000)]
)
"""A selection from a tree widget, in the nested shape the widget emits.

Each key is a selected node and its value is the selection beneath it. An empty
dict means the node with nothing chosen beneath it, which apps conventionally read
as "this node and its whole subtree"::

    {"SAP": {"MM": {"MM-SRV": {}}, "FI": {}}}

The value stays a plain nested ``dict`` in the app and on the wire, so it is the
same value an untyped ``dict[str, Any]`` field received, and configs stored in
that shape validate unchanged. Unlike ``dict[str, Any]`` it is payload-safe: every
level is bounded (1000 children per node) and every leaf must be a dict, so a
non-tree value is a validation error instead of an arbitrary payload.

Like every ``MaxItems`` bound, the limit is a design-time declaration that the
payload-safety check reads; it is not enforced when a payload is validated.

Use it for arbitrary-depth tree selections. For flat database/schema filters use
``FilterMap`` (``application_sdk.templates.contracts``).
"""


class FileReference(BaseModel, frozen=True):
    """Reference to externally-stored data (for large payloads).

    Use this instead of embedding large data directly in Input/Output.
    Store the actual data in a file/blob storage and pass only this reference.

    Temporal has a 2MB payload limit. Large data (files, blobs, large datasets)
    should be stored externally and referenced via FileReference.

    Attributes:
        local_path: Local filesystem path to the file or directory.
        storage_path: Object-store key (single file) or prefix (directory).
            Persist, materialize, upload and download all read it through
            ``normalize_key``: ``/a/f.json`` and ``./local/tmp/a/f.json`` name
            the object at ``a/f.json``, and a durable ref carries that
            canonical form. A value naming the store root is refused.
        is_durable: ``True`` when the data has been uploaded to the object
            store and ``storage_path`` is set.
        file_count: Number of files this reference covers.  Defaults to 1
            for single-file references; set to the total number of files for
            directory uploads/downloads.
        tier: Storage lifecycle tier.  Controls where the file is stored and
            whether it is automatically cleaned up at the end of a run.
            Defaults to ``StorageTier.TRANSIENT`` (cleaned up automatically).
            Set to ``StorageTier.RETAINED`` to keep the file under the
            run-scoped prefix for post-run investigation, or
            ``StorageTier.PERSISTENT`` to keep it indefinitely under
            ``persistent-artifacts/``.
        auto_materialize: When ``True`` (default), the activity interceptor
            will transparently upload (persist) ephemeral refs after a task
            completes and download (materialize) durable refs before the
            next task runs.  Set to ``False`` to opt out — the app then
            owns the upload/download lifecycle.  Useful when an app needs
            custom retry/timeout/streaming behavior the interceptor cannot
            provide (e.g. multi-GB files, lazy-streaming reads, or
            deferred materialization).
        manifest_path: Object-store key of the directory manifest — the
            exact list of files (relative path, sha256, size) a directory
            ref covers. Written by ``persist_file_reference`` as the last
            object of a directory upload, at a key outside ``storage_path``.
            When set, materialize downloads exactly those files and never
            lists the prefix, so stray objects under a reused prefix are
            ignored. ``None`` for single-file refs and for directory refs
            from producers that predate manifests; those fall back to
            listing ``storage_path``.
        store: Which object store holds the bytes ``storage_path`` names.
            ``DEPLOYMENT`` (default) for every ref the interceptor persists.
            ``App.download`` / ``App.upload`` set ``UPSTREAM`` when they read
            from or wrote to a *distinct* upstream store (SDR two-store), so
            a downstream task materialises from the store that has the data
            rather than listing an empty prefix in the deployment store. An
            app on an older SDK drops the field on decode and reads the
            deployment store, as it always did.
        size_bytes: Size in bytes of the single file this ref names, as
            recorded when it was persisted or materialised. ``None`` for
            directory refs and for refs from an SDK that predates the field.
            A hint, not a check of the stored object: a same-pod hand-off
            reuses ``local_path`` without hashing it only while the file
            still has this size and the stat its local ``.sha256`` marker
            recorded. An app on an older SDK drops the field on decode.
    """

    local_path: str | None = None
    storage_path: str | None = None
    is_durable: bool = False
    file_count: int = 1
    tier: StorageTier = StorageTier.TRANSIENT
    auto_materialize: bool = True
    manifest_path: str | None = None
    store: StoreTarget = StoreTarget.DEPLOYMENT
    size_bytes: int | None = Field(default=None, ge=0)

    @staticmethod
    def from_local(
        path: str | Path,
        *,
        tier: StorageTier = StorageTier.TRANSIENT,
    ) -> FileReference:
        """Create an ephemeral FileReference from a local filesystem path.

        For a directory, ``file_count`` is computed as the number of regular
        files under the tree (recursively); for a single file it is ``1``.
        Non-existent paths fall back to the default ``file_count=1`` so this
        helper is safe to call before the file has been written.

        Args:
            path: Local file or directory path.
            tier: Storage lifecycle tier. Defaults to
                :attr:`StorageTier.TRANSIENT` for one-off intermediary
                files. Pass :attr:`StorageTier.RETAINED` when the ref
                belongs to a workflow run and must land under the
                run-scoped ``artifacts/`` prefix (this is what the
                ``UploadInput`` / ``App.upload`` path uses by default
                and what the Atlan blob-storage gateway permits in
                production deployments).

        Returns:
            An ephemeral ``FileReference`` (``is_durable=False``) with
            ``local_path`` and ``tier`` set.
        """
        p = Path(path) if not isinstance(path, Path) else path
        # Best-effort file_count. We swallow OSError so the constructor
        # stays usable from inside Temporal sandbox where filesystem
        # inspection may not be permitted.
        try:
            from application_sdk.storage.integrity import (  # noqa: PLC0415 — circular: storage modules import contracts.types; absent on an api-only install
                is_sidecar_key,
            )
        except ModuleNotFoundError as exc:
            if not worker_only_missing(exc):
                raise

            def is_sidecar_key(key: str) -> bool:
                # api-only install: no storage layer, so nothing writes sidecars
                return False

        file_count = 1
        try:
            if p.is_dir():
                # Local ``.sha256`` markers are not data: persist and
                # verify skip them, so counting them over-declares (FND-3406).
                file_count = sum(
                    1 for f in safe_list_directory(p) if not is_sidecar_key(f.name)
                )
        except OSError:  # conformance: ignore[E009] sandbox-safe fallback to 1
            file_count = 1
        return FileReference(
            local_path=str(p),
            file_count=file_count,
            tier=tier,
        )


class GitReference(BaseModel, frozen=True):
    """Reference to a Git repository for workflow inputs.

    Temporal-safe data carrier for specifying a git repo to clone.
    Checkout precedence: commit > tag > branch.
    """

    repo_url: str
    branch: str = "main"
    path: str = ""
    tag: str = ""
    commit: str = ""
    credential: _CredentialRef | None = None


CONNECTION_QN_MIN_SEGMENTS = 3
"""Segments in the shortest addressable connection QN: ``default/<connector>/<id>``."""

_CONNECTION_ADMINS_MAX = 10000
"""Bound on each ``admin_*`` list of a Connection, generous enough for any real
connection while keeping the list inside Temporal's payload limit."""


def connection_qualified_name_defect(qualified_name: str) -> str | None:
    """Why *qualified_name* cannot address a Connection, or ``None`` when it can.

    The one definition of a well-formed connection qualified name; every reader
    that rejects one (the preflight gate, the incremental marker path, the seed
    harness) routes through here so they cannot disagree. Well-formed means at
    least :data:`CONNECTION_QN_MIN_SEGMENTS` ``/``-separated segments, each
    non-empty and unpadded. pyatlan's ``get_connector_name`` and
    atlan-publish-app both refuse anything shorter, and an empty or padded
    segment composes asset QNs no ref will ever match.

    The last segment is not required to be a numeric epoch: connections
    provisioned programmatically carry names there and crawl normally.

    Args:
        qualified_name: The candidate connection qualified name.

    Returns:
        A short reason fit for an error message (it does not repeat the value),
        or ``None`` when the name is well-formed.
    """
    if not qualified_name.strip():
        return "it is empty"
    segments = qualified_name.split("/")
    if len(segments) < CONNECTION_QN_MIN_SEGMENTS:
        return (
            f"it has {len(segments)} segment(s), not the "
            f"{CONNECTION_QN_MIN_SEGMENTS} of 'default/<connector>/<id>'"
        )
    for position, segment in enumerate(segments, start=1):
        if not segment:
            return f"segment {position} is empty"
        if segment != segment.strip():
            return f"segment {position} is padded with whitespace"
    return None


class ConnectionAttributes(BaseModel, frozen=True):
    """Minimal normalized attributes from an AE Connection object.

    Python-side uses snake_case (qualified_name, admin_users, etc.).
    Pydantic auto-converts to/from camelCase (qualifiedName, adminUsers) on
    serialization/deserialization via alias_generator + populate_by_name.

    ``extra="allow"`` ensures unknown AE fields (connector-specific attributes)
    survive round-trips without requiring SDK changes.

    Nulls
    -----

    ``qualified_name`` and ``name`` are identity: a Connection without them is
    not addressable, so an explicit ``null`` is rejected rather than coerced.
    Silently substituting ``""`` would manufacture an empty identity and push
    the failure somewhere further from its cause.

    The three ``admin_*`` fields are different. A ``null`` there is a *value*,
    not an absence — clearing ``admin_roles`` while granting ``admin_groups``
    is an ordinary ACL edit, and Atlas accepts clearing all three (which
    leaves the connection editable by nobody, but the API permits it). So an
    explicit **null** stays ``None`` rather than becoming ``[]``.

    That distinction only became observable at pyatlan 11.3.0. Up to 11.2.0
    ``to_atlas_format`` dropped explicit nulls, so a cleared field reached
    :meth:`ConnectionRef.from_connection` indistinguishable from one that was
    never set. Collapsing it back to ``[]`` here would reintroduce exactly
    that loss on the SDK's side of the boundary.

    Absence
    -------

    A field the input never mentioned is **omitted from the dump**, not
    emitted as its default. The defaults exist so Python readers get a usable
    value (``attrs.admin_users`` iterates without a ``None`` check); they are
    not claims about the Connection, and serialising them as though they were
    is how a model invents wire data.

    Concretely, before :meth:`_omit_unset_fields`, an AE payload carrying only
    ``qualifiedName`` and ``name`` round-tripped out of here as::

        {"qualifiedName": ..., "name": ..., "connectorName": null,
         "category": null, "adminUsers": [], "adminRoles": [], "adminGroups": []}

    — five keys it never had, two of them fabricated *clears*. ``UNSET`` is
    absent all the way through ``to_atlas_format``; the loss was entirely this
    model's ``default_factory``. So all three states now survive a round trip:
    **absent stays absent**, an explicit **null** stays ``null``, and ``[]``
    stays ``[]``.
    """

    qualified_name: str = ""
    name: str = ""
    connector_name: str | None = None
    category: str | None = None
    admin_users: Annotated[list[str], MaxItems(_CONNECTION_ADMINS_MAX)] | None = Field(
        default_factory=list
    )
    admin_roles: Annotated[list[str], MaxItems(_CONNECTION_ADMINS_MAX)] | None = Field(
        default_factory=list
    )
    admin_groups: Annotated[list[str], MaxItems(_CONNECTION_ADMINS_MAX)] | None = Field(
        default_factory=list
    )

    model_config = ConfigDict(
        frozen=True,
        extra="allow",
        alias_generator=to_camel,
        populate_by_name=True,
    )

    @model_serializer(mode="wrap")
    def _omit_unset_fields(
        self, handler: SerializerFunctionWrapHandler, info: SerializationInfo
    ) -> dict[str, Any]:
        """Drop declared fields the caller never set. See **Absence** above.

        Implemented here rather than by passing ``exclude_unset=True`` at the
        call sites: this is a property of the contract, not of one caller's
        taste, and the call sites are spread across
        ``testing/e2e``, ``templates/contracts`` and every Temporal payload
        conversion. A serializer also covers ``model_dump_json`` and the
        pydantic-core path Temporal takes, which a call-site flag would miss.

        ``extra="allow"`` values are untouched — an extra only exists because
        it was in the input, so it is set by definition.
        """
        data = handler(self)
        if info.exclude_unset:
            return data
        for field_name, field in type(self).model_fields.items():
            if field_name in self.model_fields_set:
                continue
            data.pop(field_name, None)
            if field.alias:
                data.pop(field.alias, None)
        return data


class ConnectionRef(BaseModel, frozen=True):
    """Typed replacement for ``connection: dict[str, Any]`` in Temporal contracts.

    Mirrors the AE wire shape:
        ``{"typeName": "Connection", "attributes": {"qualifiedName": ..., "name": ...}}``

    Python-side uses snake_case (``type_name``, ``attributes.qualified_name``).
    Pydantic auto-serializes to camelCase (``typeName``, ``qualifiedName``) via
    ``alias_generator=to_camel`` + ``serialize_by_alias=True``.

    ``extra="allow"`` on both layers ensures unknown AE fields survive
    round-trips without requiring SDK changes.

    Example::

        # From AE wire payload (camelCase):
        ref = ConnectionRef.model_validate({
            "typeName": "Connection",
            "attributes": {
                "qualifiedName": "default/snowflake/1234567890",
                "name": "My Snowflake",
                "adminUsers": ["user-1"],
            },
        })

        # Python-side access (snake_case):
        print(ref.type_name)                    # "Connection"
        print(ref.attributes.qualified_name)    # "default/snowflake/1234567890"
        print(ref.attributes.admin_users)       # ["user-1"]

        # Temporal payload (camelCase, via serialize_by_alias):
        ref.model_dump(by_alias=True)
        # {"typeName": "Connection", "attributes": {"qualifiedName": ..., ...}}
    """

    type_name: str = Field(default="Connection")
    attributes: ConnectionAttributes = Field(default_factory=ConnectionAttributes)

    model_config = ConfigDict(
        frozen=True,
        extra="allow",
        alias_generator=to_camel,
        populate_by_name=True,
        serialize_by_alias=True,
    )

    @property
    def is_unidentifiable(self) -> bool:
        """Whether this names a Connection but its qualified name cannot address it.

        The absent-key half of the identity rule on :class:`ConnectionAttributes`:
        an explicit ``null`` is rejected at validation, but an absent key falls
        through to ``""``. A present but malformed name is the same failure — see
        :func:`connection_qualified_name_defect`. Empty ``attributes`` is not this
        case — it is the default of an input with no connection widget, a
        workflow naming no connection at all. Exposed as a predicate rather than
        a validator because a raise while Temporal deserializes the workflow
        input is a task failure that retries forever; the preflight gate turns
        it into a terminal one.
        """
        attrs = self.attributes
        populated = bool(attrs.model_fields_set or attrs.model_extra)
        return (
            populated
            and connection_qualified_name_defect(attrs.qualified_name) is not None
        )

    @staticmethod
    def from_connection(conn: Connection) -> ConnectionRef:
        """Convert a pyatlan_v9 Connection (msgspec.Struct) to ConnectionRef.

        The pyatlan_v9 struct is flat (all attributes at top level with camelCase
        keys); ``to_atlas_format`` converts it to the nested Atlas API shape
        ``{"typeName": ..., "attributes": {...}}`` that ConnectionRef expects.

        Args:
            conn: A pyatlan_v9 Connection msgspec.Struct instance.

        Returns:
            A ConnectionRef with normalized snake_case fields.
        """
        from pyatlan_v9.model.transform import (  # noqa: PLC0415 — optional dep: pyatlan_v9 (vendored module not always available)
            to_atlas_format,
        )

        return ConnectionRef.model_validate(to_atlas_format(conn))

    def to_connection(self) -> Connection:
        """Convert back to a pyatlan_v9 Connection (msgspec.Struct).

        ``model_dump_json(by_alias=True)`` produces the nested Atlas API shape
        ``{"typeName": ..., "attributes": {...}}``, which
        ``Connection.from_json`` flattens into the struct.

        Always builds a ``Connection``: a ref whose ``type_name`` names some
        other asset type is coerced to one.

        Returns:
            A pyatlan_v9 Connection msgspec.Struct instance.
        """
        from pyatlan_v9.model.assets import (  # noqa: PLC0415 — optional dep: pyatlan_v9 (vendored module not always available)
            Connection,
        )

        return Connection.from_json(self.model_dump_json(by_alias=True))


if TYPE_CHECKING:
    # Served at runtime by the deprecation __getattr__ below; bound here so
    # type checkers see the real type and __all__ names a defined symbol.
    from application_sdk.credentials.ref import CredentialRef

#: name -> (replacement, why). Importable from here only as a side effect
#: of an import; served once more, with a warning naming their home.
_DEPRECATED_CONSTANTS: dict[str, tuple[str, str]] = {
    "CredentialRef": (
        "application_sdk.credentials.ref.CredentialRef",
        "it was only ever re-exported here as a side effect of an import",
    ),
}

__getattr__ = _deprecation.deprecated_module_getattr(
    __name__, _DEPRECATED_CONSTANTS, remove_in="4.0.0"
)
