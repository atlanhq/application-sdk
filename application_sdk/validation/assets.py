"""Asset-write validation built on the pyatlan_v9 ``.validate()`` backbone.

See :mod:`application_sdk.validation` for the why. This module holds the typed
result models, the single-asset check, and the transformed-output directory
walk (per-asset validation + referential-integrity second pass).

Since FND-690 it is also **the artifact wrapper's NDJSON x ``ModelSource`` cell** —
same walk, reached through :func:`~application_sdk.validation.wrapper.validate_artifact`
and reported in the shared :class:`~application_sdk.validation.artifacts.ArtifactValidationReport`
shape by :func:`validate_assets_as_artifact`. Nothing above that fold-in line changed:
the fold-in is a projection over the findings this walk already produced, plus the
shipped ``ASSET_VALIDATION_EVENT`` attribute map moved here from ``app.base`` so the
event and the check that feeds it live together.

Design constraints worth preserving if you edit this file:

* **Decode through ``from_atlas_json``, not ``<ConcreteType>.from_json``.**
  The two disagree about where relationships live. ``from_json`` reads the
  strict nested shape and picks them up **only** from ``relationshipAttributes``;
  ``from_atlas_json`` flattens ``attributes`` and ``relationshipAttributes``
  together first, so it accepts both. Connector transformed output puts
  relationships in ``attributes`` on purpose (see ``serialize_entity`` in the
  connector apps — "publish app expects them there"), which the strict decoder
  silently dropped. It also resolves the concrete type itself and is ~6x
  faster. See :func:`_deserialize`.
* **Concrete type resolution is load-bearing.** A generic ``Asset`` has only the
  3-field base ``.validate()`` and drops every typed relationship attribute.
  Resolving the concrete class is what unlocks the ``for_creation`` hierarchy
  checks and the typed parent relationships the referential pass reads.
* **Relationships are discovered, not hard-coded.** The referential pass reads
  whatever relationship references each asset actually carries in the NDJSON
  (enumerated generically off the Struct's relationship-typed fields) and
  cross-validates that every referenced ``(typeName, qualifiedName)`` also
  appears as an emitted asset. There is deliberately no per-type parent map —
  Atlan has hundreds of relationships and the set changes constantly.
* **One NDJSON walk in the tree.** The line iterator this module used to own now
  lives in :mod:`application_sdk.validation.ndjson` as ``iter_ndjson_lines`` and is
  imported from there. It was already format-generic, and a second copy would be a
  second set of decisions about blank lines, file ordering and directory recursion
  to keep in sync.
* **Bounded memory.** The referential pass keys on the compound
  ``(typeName, qualifiedName)`` and spills both the present-asset set and the
  referenced-target set to disk via
  :class:`~application_sdk.common.spillable_dict.SpillableDict`, so a
  multi-million-asset batch never blows the heap.
"""

from __future__ import annotations

import ast
import collections
import functools
import re
import typing
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

import msgspec
from pyatlan_v9.model.assets import Asset
from pyatlan_v9.model.assets.referenceable import RelatedReferenceable
from pyatlan_v9.model.transform import from_atlas_json

from application_sdk.common.spillable_dict import SpillableDict
from application_sdk.constants import ASSET_VALIDATION_MAX_ITEMS_PER_AXIS
from application_sdk.contracts.types import (
    CONNECTION_QN_MIN_SEGMENTS,
    connection_qualified_name_defect,
)
from application_sdk.observability.logger_adaptor import (
    ASSET_VALIDATION_MATRIX_KEY,
    ASSET_VALIDATION_SUMMARY_KEY,
    get_logger,
)
from application_sdk.validation import artifacts as _artifacts
from application_sdk.validation._ndjson_walk import iter_ndjson_lines
from application_sdk.validation.artifacts import (
    OUTCOME_ABSENT,
    ArtifactFailureKind,
    ArtifactValidationFailure,
    ArtifactValidationReport,
    ModelDeclaration,
    _location,
)
from application_sdk.validation.asset_rules import (
    AssetCreationRules,
    creation_rule_errors,
)

__all__ = [
    "asset_validation_event_fields",
    "ASSET_VALIDATION_MATRIX_ERROR_MAXLEN",
    "asset_validation_matrix_json",
    "ASSET_VALIDATION_REPORT_LINE_MAXLEN",
    "asset_validation_summary_json",
    "ASSET_VALIDATION_SUMMARY_MAX_ROWS",
    "AssetArtifactReport",
    "AssetBatchScope",
    "AssetValidationFailure",
    "AssetValidationOutcome",
    "AssetValidationReport",
    "REFERENTIAL_CHECK_NOT_REQUESTED",
    "REFERENTIAL_CHECK_RAN",
    "REFERENTIAL_CHECK_SKIPPED_UNAVAILABLE",
    "REFERENTIAL_CHECK_UNKNOWN",
    "ReferentialFailure",
    "summarize_asset_validation",
    "supports_asset_model",
    "validate_asset",
    "validate_assets_as_artifact",
    "validate_transformed_dir",
]


logger = get_logger(__name__)


# ---------------------------------------------------------------------------
# Typed result models
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AssetValidationFailure:
    """A single asset that failed per-asset (``.validate()``) checks."""

    file: str
    """NDJSON file the record came from ("" if validated in-memory)."""
    line: int
    """1-based line number within ``file`` (0 if validated in-memory)."""
    type_name: str
    """Atlas ``typeName`` of the offending asset (best-effort)."""
    qualified_name: str
    """``qualifiedName`` of the offending asset (best-effort)."""
    errors: list[str]
    """Messages surfaced by pyatlan_v9's ``.validate()`` (or a deserialize error)."""
    deserialize_error: bool = False
    """True when the record could not be decoded at all (counted in
    ``undeserializable``), as opposed to a decoded asset that failed ``.validate()``."""
    decode_reason: str = ""
    """Value-free class of a decode failure — ``malformed_json``,
    ``schema_mismatch:<path>`` or the exception class name. Empty unless
    ``deserialize_error``."""


@dataclass(frozen=True)
class ReferentialFailure:
    """A relationship reference whose target asset is absent from the batch.

    Captures the missing target plus a representative referencing asset. A single
    missing target (e.g. one un-emitted parent Table) is reported once, with
    ``reference_count`` recording how many assets in the batch pointed at it.
    """

    missing_type_name: str
    """``typeName`` of the referenced asset that is not present in the batch."""
    missing_qualified_name: str
    """``qualifiedName`` of the absent referenced asset."""
    reference_count: int
    """How many relationship references in the batch pointed at this target."""
    file: str
    """NDJSON file of a representative referencing asset."""
    line: int
    """1-based line of the representative referencing asset."""
    type_name: str
    """``typeName`` of the representative referencing asset."""
    qualified_name: str
    """``qualifiedName`` of the representative referencing asset."""
    relationship: str
    """The relationship attribute the reference came through (e.g. ``table``)."""


REFERENTIAL_CHECK_RAN: Final = "ran"
REFERENTIAL_CHECK_NOT_REQUESTED: Final = "not_requested"
REFERENTIAL_CHECK_SKIPPED_UNAVAILABLE: Final = "skipped_unavailable"
#: A report not produced by the walk (e.g. built by hand) cannot say.
REFERENTIAL_CHECK_UNKNOWN: Final = "unknown"


_FAILURE_INVALID: Final = "invalid"
_FAILURE_UNDESERIALIZABLE: Final = "undeserializable"
_FAILURE_ORPHAN: Final = "orphan"

_SummaryKey = tuple[str, str, str]
"""``(kind, type_name, detail)`` — one ``asset_validation_summary`` row's key."""


_DROPPED_SUMMARY_MAX_KEYS: Final = 1_000
"""Most distinct ``(kind, type_name, detail)`` keys
:attr:`AssetValidationReport.dropped_summary` holds. Ten times
:data:`ASSET_VALIDATION_SUMMARY_MAX_ROWS`, the most rows the event emits, so a
real batch, which sits far below either, gets an exact summary. Only a batch
whose keys are themselves record data reaches it."""


def _retained_failures() -> int:
    """How many failures, and separately orphans, a report keeps as samples.

    The same number as the field-map cells keep
    (:data:`~application_sdk.validation.artifacts._RETAINED_FAILURES`), read at
    call time so one cap governs both reports and a test that lifts it lifts it
    for both.
    """
    return _artifacts._RETAINED_FAILURES


def _failure_summary_key(failure: AssetValidationFailure) -> Iterator[_SummaryKey]:
    """The ``asset_validation_summary`` keys one per-asset failure counts toward.

    An undeserializable record counts once, under its decode reason. A decoded
    asset counts once under each distinct rule it broke.
    """
    if failure.deserialize_error:
        reason = failure.decode_reason or "unknown"
        yield (_FAILURE_UNDESERIALIZABLE, failure.type_name, f"decode:{reason}")
        return
    rules = {rule for error in failure.errors for rule in _validation_rules(error)}
    for rule in sorted(rules or (_RULE_OTHER,)):
        yield (_FAILURE_INVALID, failure.type_name, rule)


def _orphan_summary_key(orphan: ReferentialFailure) -> _SummaryKey:
    """The ``asset_validation_summary`` key one orphan counts toward."""
    return (_FAILURE_ORPHAN, orphan.missing_type_name, orphan.relationship)


@dataclass
class AssetValidationReport:
    """Aggregate outcome of validating a batch of transformed assets.

    :attr:`failures` and :attr:`orphans` are bounded samples when recorded through
    :meth:`add_failure` and :meth:`add_orphan`: the first
    :data:`~application_sdk.constants.ASSET_VALIDATION_MAX_ITEMS_PER_AXIS` of each
    are kept and every later one is only counted. Every count the report gives —
    :attr:`failed`, :attr:`orphan_count`, :attr:`ok`, the ``format_report()``
    headline and overflow lines, the event's summary — is the samples plus what was
    only counted, so it reflects the whole batch. A report built by hand, with
    every failure in the lists, still reads the same.
    """

    total: int = 0
    """Total NDJSON records seen."""
    passed: int = 0
    """Records that passed per-asset validation (independent of orphan status)."""
    undeserializable: int = 0
    """Records that could not be decoded into a pyatlan_v9 asset."""
    failures: list[AssetValidationFailure] = field(default_factory=list)
    """Sample per-asset validation failures (includes deserialize failures), in
    scan order. Read :attr:`failed` for the total, never ``len(failures)``.

    Before FND-6146 :func:`validate_transformed_dir` kept every failure here. It
    now keeps a sample; a consumer that counted this list must read
    :attr:`failed` instead."""
    orphans: list[ReferentialFailure] = field(default_factory=list)
    """Sample referential-integrity failures from the second pass. Read
    :attr:`orphan_count` for the total, never ``len(orphans)``."""
    referential_check: str = REFERENTIAL_CHECK_UNKNOWN
    """Whether the orphan pass ran: ``ran``, ``not_requested`` (the caller turned
    it off, e.g. an incomplete fan-in batch) or ``skipped_unavailable`` (no spill
    store). Zero orphans means "none found" only when this is ``ran``."""
    dropped_failures: dict[str, int] = field(default_factory=dict)
    """Per-asset failures counted but not kept, by kind: ``invalid`` or
    ``undeserializable``."""
    dropped_orphans: int = 0
    """Orphans counted but not kept."""
    dropped_summary: dict[_SummaryKey, tuple[int, int]] = field(default_factory=dict)
    """What the dropped failures and orphans contribute to
    :func:`asset_validation_summary_json`, keyed ``(kind, type_name, detail)`` to
    ``(count, references)``. Tallied as each one is dropped, so the summary stays
    complete over the whole batch without the report holding every failure.

    Holds at most :data:`_DROPPED_SUMMARY_MAX_KEYS` keys. A real batch has far
    fewer (types x rules), but a key is built partly from record data: an
    undecodable record's raw ``typeName``, a decode path, an orphan's target
    type. So a batch with a different garbage ``typeName`` on every line would
    otherwise grow this map with the batch. A key past the cap is tallied into
    :attr:`dropped_summary_overflow` instead."""
    dropped_summary_overflow: tuple[int, int] = (0, 0)
    """``(count, references)`` of dropped failures and orphans whose summary key
    arrived after :attr:`dropped_summary` was full. Reported in the summary's
    ``kind="truncated"`` row, so every total survives the cap."""

    # -- recording -------------------------------------------------------

    def add_failure(self, failure: AssetValidationFailure) -> None:
        """Record one per-asset failure: kept as a sample while fewer than the cap
        are held, otherwise counted by kind and tallied into the summary.

        Does not touch :attr:`undeserializable`, which the walk counts itself.
        """
        if len(self.failures) < _retained_failures():
            self.failures.append(failure)
            return
        kind = (
            _FAILURE_UNDESERIALIZABLE if failure.deserialize_error else _FAILURE_INVALID
        )
        self.dropped_failures[kind] = self.dropped_failures.get(kind, 0) + 1
        for key in _failure_summary_key(failure):
            self._tally(key, 1, 0)

    def add_orphan(self, orphan: ReferentialFailure) -> None:
        """Record one orphan: kept as a sample while fewer than the cap are held,
        otherwise counted and tallied into the summary."""
        if len(self.orphans) < _retained_failures():
            self.orphans.append(orphan)
            return
        self.dropped_orphans += 1
        self._tally(_orphan_summary_key(orphan), 1, orphan.reference_count)

    def _tally(self, key: _SummaryKey, count: int, references: int) -> None:
        held = self.dropped_summary.get(key)
        if held is None and len(self.dropped_summary) >= _DROPPED_SUMMARY_MAX_KEYS:
            over_count, over_references = self.dropped_summary_overflow
            self.dropped_summary_overflow = (
                over_count + count,
                over_references + references,
            )
            return
        held_count, held_references = held or (0, 0)
        self.dropped_summary[key] = (held_count + count, held_references + references)

    # -- derived ---------------------------------------------------------

    @property
    def ok(self) -> bool:
        """True when nothing failed on any axis."""
        return (
            self.failed == 0 and self.orphan_count == 0 and self.undeserializable == 0
        )

    @property
    def failed(self) -> int:
        """Count of per-asset validation failures, kept or not (includes the
        undeserializable records)."""
        return len(self.failures) + sum(self.dropped_failures.values())

    @property
    def orphan_count(self) -> int:
        """Count of distinct missing reference targets, kept or not."""
        return len(self.orphans) + self.dropped_orphans

    def format_report(
        self, *, max_items: int = ASSET_VALIDATION_MAX_ITEMS_PER_AXIS
    ) -> str:
        """Render a human-readable summary.

        ``max_items`` caps how many failures/orphans are *listed* (per axis),
        never how many are examined — the headline counts always reflect the full
        batch. Defaults to :data:`~application_sdk.constants.ASSET_VALIDATION_MAX_ITEMS_PER_AXIS`,
        the same cap the upload activity applies to the structured
        ``asset_validation_matrix`` telemetry, so the two surfaces stay in lockstep.
        """
        # ``failed`` includes the undeserializable records, so report the two
        # disjointly: "invalid" is the per-asset validation failures only, with
        # undeserializable counted separately.
        invalid = self.failed - self.undeserializable
        lines = [
            f"Asset validation: {self.passed}/{self.total} passed, "
            f"{invalid} invalid, {self.orphan_count} orphaned, "
            f"{self.undeserializable} undeserializable"
        ]
        for failure in self.failures[:max_items]:
            loc = _location(failure.file, failure.line)
            if failure.deserialize_error:
                label = failure.qualified_name or "<unparseable record>"
                lines.append(
                    f"  UNDESERIALIZABLE {label}{loc}: " + "; ".join(failure.errors)
                )
            else:
                label = failure.qualified_name or "<no qualifiedName>"
                lines.append(
                    f"  INVALID [{failure.type_name or '?'}] {label}{loc}: "
                    + "; ".join(failure.errors)
                )
        # Split the overflow so undeserializable records are not miscounted as
        # "invalid assets" — matching the disjoint headline. Counted failures
        # are overflow too: they were never kept, so never listed.
        remaining = self.failures[max_items:]
        extra_invalid = sum(
            1 for f in remaining if not f.deserialize_error
        ) + self.dropped_failures.get(_FAILURE_INVALID, 0)
        extra_undeser = sum(
            1 for f in remaining if f.deserialize_error
        ) + self.dropped_failures.get(_FAILURE_UNDESERIALIZABLE, 0)
        if extra_invalid > 0:
            lines.append(f"  ... and {extra_invalid} more invalid assets")
        if extra_undeser > 0:
            lines.append(f"  ... and {extra_undeser} more undeserializable records")
        for orphan in self.orphans[:max_items]:
            loc = _location(orphan.file, orphan.line)
            lines.append(
                f"  ORPHAN [{orphan.missing_type_name}] "
                f"{orphan.missing_qualified_name} referenced but not present in "
                f"batch — referenced by {orphan.reference_count} asset(s), e.g. "
                f"[{orphan.type_name}] {orphan.qualified_name}{loc} "
                f"via '{orphan.relationship}'"
            )
        extra_orphans = self.orphan_count - min(len(self.orphans), max_items)
        if extra_orphans > 0:
            lines.append(f"  ... and {extra_orphans} more orphans")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Compound-key encoding + generic relationship discovery
# ---------------------------------------------------------------------------

_KEY_SEP = "\x00"
"""Separator for the ``(typeName, qualifiedName)`` compound key. NUL never
appears in a typeName or qualifiedName, so the encoding is unambiguous."""


def _compound_key(type_name: str, qualified_name: str) -> str:
    return f"{type_name}{_KEY_SEP}{qualified_name}"


def _usable_str(value: object) -> str | None:
    """Return ``value`` when it is a non-empty ``str``, else ``None``.

    pyatlan_v9 marks unset fields with an ``UNSET`` sentinel (not ``None``), so a
    concrete ``str`` check is the sentinel-agnostic way to ask "is this set?".
    """
    return value if isinstance(value, str) and value else None


def _annotation_is_relationship(annotation: object) -> bool:
    """True when a field annotation references a ``RelatedReferenceable`` subclass.

    Handles the ``Union[RelatedX, None, UnsetType]`` / ``Union[List[RelatedX],
    ...]`` shapes pyatlan_v9 uses for relationship fields by recursing into type
    arguments.
    """
    if isinstance(annotation, type):
        try:
            return issubclass(annotation, RelatedReferenceable)
        except TypeError:
            return False
    return any(_annotation_is_relationship(arg) for arg in typing.get_args(annotation))


@functools.cache
def _relationship_field_names(cls: type) -> tuple[str, ...]:
    """Relationship-typed field names for a concrete asset class (cached per class).

    Derived from the class's own field annotations, so it tracks the real
    relationship set — no hand-maintained list to drift.
    """
    return tuple(
        f.name
        for f in msgspec.structs.fields(cls)
        if _annotation_is_relationship(f.type)
    )


def _iter_relationship_refs(asset: Asset) -> Iterator[tuple[str, str, str]]:
    """Yield ``(relationship_field, target_typeName, target_qualifiedName)``.

    Enumerates every relationship reference the asset actually carries — single
    or list-valued — that identifies its target by qualifiedName. References that
    only carry a guid (no qualifiedName) are skipped: they cannot be cross-checked
    against the qualifiedName-keyed present-set.
    """
    for name in _relationship_field_names(type(asset)):
        value = getattr(asset, name, None)
        if isinstance(value, RelatedReferenceable):
            candidates: tuple = (value,)
        elif isinstance(value, list):
            candidates = tuple(value)
        else:
            continue
        for ref in candidates:
            if not isinstance(ref, RelatedReferenceable):
                continue
            target_tn = _usable_str(getattr(ref, "type_name", None))
            target_qn = _usable_str(getattr(ref, "qualified_name", None))
            if target_tn and target_qn:
                yield name, target_tn, target_qn


# ---------------------------------------------------------------------------
# Connection scoping of qualifiedNames (FND-3523)
# ---------------------------------------------------------------------------
#
# Every connection-scoped Atlas qualifiedName starts ``default/<connector>/<id>``.
# A connector that builds one without that prefix — or points at a same-connection
# parent it never emits — gets ``ATLAS-404-00-00A`` from publish, on every run, until
# the connector is fixed. pyatlan's per-type patterns catch neither: most types have
# no pattern, and the ones that do check segment counts, not the prefix.


def _is_connection_scoped(qualified_name: str) -> bool:
    """True when ``qualified_name`` is a connection, or sits under one.

    Its first three segments must form a well-formed connection qualifiedName by
    :func:`~application_sdk.contracts.types.connection_qualified_name_defect` — the
    one definition every reader shares. That rule accepts a non-numeric ``<id>``
    (programmatically provisioned connections carry names there), so this must too:
    a stricter local pattern would fail references those connections publish fine.
    """
    head = qualified_name.split("/", CONNECTION_QN_MIN_SEGMENTS)
    connection = "/".join(head[:CONNECTION_QN_MIN_SEGMENTS])
    return connection_qualified_name_defect(connection) is None


_UNSCOPED_TYPE_NAMES: Final = frozenset(
    {
        "AtlasGlossary",
        "AtlasGlossaryCategory",
        "AtlasGlossaryTerm",
        "AuthPolicy",
        "Badge",
        "DataDomain",
        "DataProduct",
        "Link",
        "Persona",
        "Purpose",
        "Readme",
        "Stakeholder",
        "StakeholderTitle",
    }
)
"""Types whose qualifiedName is not under a connection, so a reference to one is
exempt from the prefix check. An allowlist on purpose: a new exception is added
here when it turns up, rather than inferred from the type model."""

_CONNECTION_PREFIX_EXAMPLE: Final = "default/<connector>/<id>/"


def _connection_prefix_errors(
    qualified_name: str,
    connection_qualified_name: str,
    type_name: str,
    refs: Sequence[tuple[str, str, str]],
) -> list[str]:
    """Messages for qualifiedNames that do not carry their connection prefix.

    * The asset's own ``qualifiedName`` must start ``connectionQualifiedName + "/"``.
      Only checked when the record states its connection — a record without one
      (a relationship-only update, a glossary term) has nothing to compare against.
    * Every reference qualifiedName must be well-formed and connection-scoped. It
      may point at another connection (cross-connection lineage); only the shape is
      checked here. References carrying no qualifiedName (guid- or ARS-identity
      references) never reach this — :func:`_iter_relationship_refs` skips them.

    Reference failures are reported once per relationship field, with a count, so an
    asset carrying thousands of malformed list entries yields one message per field.
    """
    errors: list[str] = []
    if (
        connection_qualified_name
        and qualified_name
        and type_name != "Connection"
        and not qualified_name.startswith(connection_qualified_name + "/")
    ):
        errors.append(
            f"qualified_name '{qualified_name}' lacks its connection prefix "
            f"'{connection_qualified_name}/'"
        )
    bad_refs: dict[str, list[str]] = {}
    for rel_name, target_tn, target_qn in refs:
        if target_tn in _UNSCOPED_TYPE_NAMES or _is_connection_scoped(target_qn):
            continue
        bad_refs.setdefault(rel_name, []).append(target_qn)
    for rel_name, target_qns in bad_refs.items():
        more = f" (and {len(target_qns) - 1} more)" if len(target_qns) > 1 else ""
        errors.append(
            f"{rel_name} reference '{target_qns[0]}' lacks its connection prefix "
            f"'{_CONNECTION_PREFIX_EXAMPLE}'{more}"
        )
    return errors


def _is_same_connection(target_qn: str, connection_qualified_name: str) -> bool:
    """True when the referential pass must find ``target_qn`` in the batch.

    A reference under the referrer's own connection points at something this run
    should have emitted. Anything else — cross-connection lineage, the connection
    itself, an unscoped type such as a glossary term — exists outside this output,
    so its absence here is not an orphan. A referrer that states no connection keeps
    the original behaviour: every reference is checked.
    """
    if not connection_qualified_name:
        return True
    return target_qn.startswith(connection_qualified_name + "/")


# ---------------------------------------------------------------------------
# Deserialization
# ---------------------------------------------------------------------------


def _deserialize(raw: bytes) -> Asset:
    """Decode one NDJSON line into its concrete pyatlan_v9 asset Struct.

    Uses ``from_atlas_json`` rather than ``<ConcreteType>.from_json``. The two
    differ in a way that matters here: ``from_json`` decodes the strict nested
    shape and picks relationships up **only** from ``relationshipAttributes``,
    whereas ``from_atlas_json`` flattens ``attributes`` and
    ``relationshipAttributes`` together before converting.

    Connector transformed output puts relationships in ``attributes``. That is
    deliberate — see ``serialize_entity`` in the connector apps, "publish app
    expects them there" — so the strict decoder silently dropped every
    relationship, leaving ``column.table`` and friends UNSET and failing every
    create-time parent check. Fleet-wide that read as ~98% of assets invalid
    when nothing was actually wrong with them.

    The transformed-output schema is a cross-repo contract this repo consumes
    but does not own. Follow-up: FND-119 tracks documenting it explicitly (and
    adding a contract-level fixture) so a producer-side format change fails
    loudly here instead of drifting silently.

    ``from_atlas_json`` accepts both shapes, so this is a widening, not a swap:
    payloads that already carry relationships under ``relationshipAttributes``
    decode exactly as before. It also resolves the concrete type itself, which
    is why the typeName probe this used to need is gone, and it measures ~6x
    faster than the per-class nested decoder (≈200k vs ≈31k records/sec).

    Raises whatever msgspec/pyatlan raise on malformed input — callers convert
    that into an ``undeserializable`` count rather than letting it abort a batch.
    """
    return from_atlas_json(raw)


class _TypeNameProbe(msgspec.Struct):
    """Reads only ``typeName`` — every other key is skipped, not decoded."""

    typeName: str = ""


_TYPE_NAME_PROBE = msgspec.json.Decoder(_TypeNameProbe)
_VALIDATION_ERROR_PATH = re.compile(r" - at `\$([^`]*)`\Z")
_PATH_INDEX = re.compile(r"\[\d+\]")


def _probe_type_name(raw: bytes) -> str:
    """Best-effort ``typeName`` of a record the full decode rejected, so a decode
    failure still attributes to an asset type. ``""`` when even that is unreadable."""
    try:
        return _TYPE_NAME_PROBE.decode(raw).typeName
    except (msgspec.DecodeError, UnicodeDecodeError):
        return ""  # conformance: ignore[E007] the full decode failure is already recorded; "" is the documented "type unknown" value


def _decode_reason(exc: BaseException) -> str:
    """Classify a decode failure without its record values.

    msgspec's ``ValidationError`` names the offending path (``... - at
    `$.columnCount```); list indexes collapse to ``[]`` so the key is per field,
    not per element.
    """
    if isinstance(exc, msgspec.ValidationError):
        match = _VALIDATION_ERROR_PATH.search(str(exc))
        if match is None:
            return "schema_mismatch"
        path = _PATH_INDEX.sub("[]", match.group(1)).lstrip(".")
        return f"schema_mismatch:{path}" if path else "schema_mismatch"
    if isinstance(exc, msgspec.DecodeError):
        return "malformed_json"
    return type(exc).__name__


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def validate_asset(
    asset: Asset,
    *,
    for_creation: bool = True,
    creation_rules: frozenset[AssetCreationRules] = frozenset(),
) -> list[str]:
    """Run pyatlan_v9's ``.validate()`` and return its error messages.

    Returns an empty list when the asset is valid. Never raises — a failed
    validation surfaces as the returned messages.

    Args:
        asset: A concrete pyatlan_v9 asset instance.
        for_creation: When True (default), also enforce the create-time hierarchy
            checks. Connector runs currently assume a first-time run against a
            source, so everything they emit as transformed output is for initial
            creation.
        creation_rules: Extra create-time checks pyatlan no longer runs (see
            :mod:`application_sdk.validation.asset_rules`). Applied only with
            ``for_creation``; empty (default) keeps pyatlan's behaviour.
    """
    try:
        asset.validate(for_creation=for_creation)
    except Exception as exc:  # noqa: BLE001 — "Never raises": any validate() error surfaces as a message, never aborts the batch
        errors = [str(exc)]
    else:
        errors = []
    if for_creation and creation_rules:
        errors += creation_rule_errors(asset, creation_rules)
    return errors


def validate_transformed_dir(
    path: str | Path | Sequence[str | Path],
    *,
    for_creation: bool = True,
    check_referential_integrity: bool = True,
    creation_rules: frozenset[AssetCreationRules] = frozenset(),
) -> AssetValidationReport:
    """Validate every transformed-output asset under ``path``.

    Walks the NDJSON (``*.json``) files once. For each record it decodes the
    concrete pyatlan_v9 asset and runs :func:`validate_asset` (pass 1). When
    ``check_referential_integrity`` is set, that same walk records two things —
    the compound ``(typeName, qualifiedName)`` of every emitted **asset**, and
    the compound key of every asset **referenced by a relationship** — and a
    second pass then flags every referenced target that is not itself present in
    the batch (the orphan / dangling-parent case). Relationships are discovered
    from the data, not a hard-coded list. **Every line is always scanned** — the
    report reflects the full batch, not a sample.

    Two connection-scoping checks ride the same walk (FND-3523), because a miss on
    either fails publish with ``ATLAS-404-00-00A``:

    * **Prefix** (per-asset, always on): an asset's own ``qualifiedName`` must start
      with its ``connectionQualifiedName + "/"``, and every reference qualifiedName
      must be well-formed ``default/<connector>/<id>/...`` — it may name another
      connection. A miss is an ``invalid`` failure with a ``connection_prefix:<field>``
      rule key.
    * **Same-connection references exist**: the orphan pass only checks references
      under the referrer's own connection. Cross-connection lineage and unscoped
      targets (glossary terms, the connection itself) live outside this output and
      are not orphans. Run it on a full extract: an incremental run that skips
      unchanged parents will report them.

    Args:
        path: A transformed-output directory (e.g. ``.../transformed``) or file,
            or a sequence of them read as one batch — the declared parts of a
            fanned-in hand-off. The referential pass spans the whole batch, so
            a parent emitted by one part satisfies a child in another
            (FND-3414).
        for_creation: Passed through to each asset's ``.validate()``.
        check_referential_integrity: Run the referential second pass.
        creation_rules: Extra create-time checks, passed through to
            :func:`validate_asset`.

    Returns:
        An :class:`AssetValidationReport` aggregating all axes of failure.
    """
    report = AssetValidationReport()
    referential = check_referential_integrity
    present: SpillableDict | None = None
    referenced: SpillableDict | None = None
    if referential:
        try:
            present = SpillableDict()
            referenced = SpillableDict()
        except ImportError:
            # rocksdict is a core dependency (FND-3414), so this is reachable
            # only in an environment that removed it by hand. Fall back to
            # per-asset validation; the warning below (outside the except so the
            # ImportError stack isn't logged) tells the caller the orphan pass
            # was skipped.
            referential = False
            if present is not None:
                present.close()
                present = None
        except Exception:
            # A non-ImportError while allocating the spill-backed maps (e.g. the
            # second allocation fails after the first succeeded) must not leak the
            # first map's temp dir: close what was allocated, then re-raise.
            if present is not None:
                present.close()
                present = None
            if referenced is not None:
                referenced.close()
                referenced = None
            raise
    if referential:
        report.referential_check = REFERENTIAL_CHECK_RAN
    elif check_referential_integrity:
        report.referential_check = REFERENTIAL_CHECK_SKIPPED_UNAVAILABLE
    else:
        report.referential_check = REFERENTIAL_CHECK_NOT_REQUESTED
    if check_referential_integrity and not referential:
        logger.warning(
            "rocksdict unavailable — skipping referential-integrity (orphan) "
            "validation; per-asset validation still runs"
        )

    try:
        for file_path, line_no, raw in iter_ndjson_lines(path):
            report.total += 1
            try:
                asset = _deserialize(raw)
            except Exception as exc:  # noqa: BLE001 — any decode failure is a data defect, not a crash
                report.undeserializable += 1
                report.add_failure(
                    AssetValidationFailure(
                        file=file_path,
                        line=line_no,
                        type_name=_probe_type_name(raw),
                        qualified_name="",
                        errors=[f"could not deserialize as an Atlan asset: {exc}"],
                        deserialize_error=True,
                        decode_reason=_decode_reason(exc),
                    )
                )
                continue

            type_name = _usable_str(getattr(asset, "type_name", None)) or ""
            qualified_name = _usable_str(getattr(asset, "qualified_name", None)) or ""
            connection_qn = (
                _usable_str(getattr(asset, "connection_qualified_name", None)) or ""
            )
            refs = tuple(_iter_relationship_refs(asset))

            errors = validate_asset(
                asset, for_creation=for_creation, creation_rules=creation_rules
            )
            errors += _connection_prefix_errors(
                qualified_name, connection_qn, type_name, refs
            )
            if errors:
                report.add_failure(
                    AssetValidationFailure(
                        file=file_path,
                        line=line_no,
                        type_name=type_name,
                        qualified_name=qualified_name,
                        errors=errors,
                    )
                )
            else:
                report.passed += 1

            if referential and present is not None and referenced is not None:
                if type_name and qualified_name:
                    present[_compound_key(type_name, qualified_name)] = True
                # Record every relationship target, deduped by target key: keep a
                # representative referencing asset and count the references so a
                # single missing parent is reported once, not once per child.
                for rel_name, target_tn, target_qn in refs:
                    if not _is_same_connection(target_qn, connection_qn):
                        continue
                    target_key = _compound_key(target_tn, target_qn)
                    existing = referenced.get(target_key)
                    if existing is None:
                        referenced[target_key] = (
                            target_tn,
                            target_qn,
                            1,
                            file_path,
                            line_no,
                            type_name,
                            qualified_name,
                            rel_name,
                        )
                    else:
                        referenced[target_key] = (
                            existing[:2] + (existing[2] + 1,) + existing[3:]
                        )

        # Pass 2: the present-set is complete, so cross-validate every referenced
        # target against it regardless of emit order within the batch.
        if referential and present is not None and referenced is not None:
            for target_key in referenced.keys():
                if target_key in present:
                    continue
                (
                    target_tn,
                    target_qn,
                    count,
                    file_path,
                    line_no,
                    type_name,
                    qualified_name,
                    rel_name,
                ) = referenced[target_key]
                report.add_orphan(
                    ReferentialFailure(
                        missing_type_name=target_tn,
                        missing_qualified_name=target_qn,
                        reference_count=count,
                        file=file_path,
                        line=line_no,
                        type_name=type_name,
                        qualified_name=qualified_name,
                        relationship=rel_name,
                    )
                )
    finally:
        if referenced is not None:
            referenced.close()
        if present is not None:
            present.close()

    return report


# ---------------------------------------------------------------------------
# The wrapper cell: NDJSON x ModelSource (ADR-0020, FND-690)
# ---------------------------------------------------------------------------
#
# Everything above predates the wrapper and is unchanged. Everything below is the
# same check reached through the generic seam: ``validate_transformed_dir`` *is* the
# NDJSON x ``ModelSource`` cell, so this is a projection, not a second scan. One
# walk, one set of findings, two report vocabularies over it.
#
# Why two vocabularies rather than one: the shared ``ArtifactValidationReport``
# speaks in units, declared fields and failure kinds, while ``ASSET_VALIDATION_EVENT``
# shipped speaking in assets, orphans and undeserializable records. That event's
# name and every attribute key are a contract — dashboards and alert rules key off
# the exact strings and v3 has shipped consumers — so the asset vocabulary is kept
# verbatim and carried *alongside* the shared shape rather than translated into it.


def supports_asset_model(model: object) -> bool:
    """True when ``model`` is a class this cell can decode NDJSON records into.

    The cell delegates to ``pyatlan_v9``'s per-asset ``.validate()`` and decodes
    through ``from_atlas_json``, both specific to the asset model — so an arbitrary
    class exposing a callable ``validate`` is **not** something this cell can check,
    however well-shaped it looks to
    :class:`~application_sdk.validation.sources.ModelSource`.

    Answering ``False`` there is what turns "we cannot check this" into a reported
    ``unsupported`` outcome naming the cell. The alternative is worse in a specific
    way: decoding every record with the wrong decoder would report a whole artifact
    as ``undecodable``, which reads as a data defect and blames the app for the
    SDK's inability to delegate.
    """
    return isinstance(model, type) and issubclass(model, Asset)


@dataclass
class AssetArtifactReport(ArtifactValidationReport):
    """The NDJSON x ``ModelSource`` cell's report: the shared shape plus asset detail.

    An :class:`~application_sdk.validation.artifacts.ArtifactValidationReport`, so
    the wrapper stamps it and every generic consumer reads it unchanged — with the
    scan's own :class:`AssetValidationReport` carried on :attr:`assets` for the two
    surfaces that speak the asset vocabulary: the shipped ``ASSET_VALIDATION_EVENT``
    attribute map and its human-readable ``format_report()`` body.

    The detail is *carried*, not re-derived, which is what makes the event
    byte-identical across the fold-in by construction:
    :func:`asset_validation_event_fields` is handed the very object the pre-wrapper
    hook emitted from.

    The shared counts and :attr:`assets` are populated together in
    :func:`validate_assets_as_artifact`, off one walk — they cannot disagree.

    Both are bounded the same way (FND-6146): each keeps a capped sample of
    failures and counts the rest, so the report's size does not grow with the
    number of failing records. That matters because the artifact interceptor's
    model-sourced arm pickles this report from its isolated child back into the
    worker.
    """

    assets: AssetValidationReport = field(default_factory=AssetValidationReport)
    """The scan's findings in the asset vocabulary (per-asset failures + orphans)."""


def _as_record_failure(failure: AssetValidationFailure) -> ArtifactValidationFailure:
    """Project one per-asset finding onto the shared failure shape.

    ``deserialize_error`` becomes ``undecodable`` and everything else becomes
    ``invalid`` — the same split the matrix makes, so the shared report's derived
    ``undecodable`` count *equals* ``AssetValidationReport.undeserializable`` rather
    than approximating it.

    ``field`` stays "" and the messages are carried verbatim. The shared vocabulary
    addresses a unit positionally (``file:line``) and has no room for an asset's
    ``(typeName, qualifiedName)``; rewriting the model's own ``.validate()``
    messages to smuggle it in would make the two surfaces disagree about what the
    model said. The identity is on :attr:`AssetArtifactReport.assets` instead.
    """
    return ArtifactValidationFailure(
        kind="undecodable" if failure.deserialize_error else "invalid",
        file=failure.file,
        line=failure.line,
        errors=list(failure.errors),
    )


def _as_reference_failure(orphan: ReferentialFailure) -> ArtifactValidationFailure:
    """Project one orphan onto the shared failure shape.

    ``missing`` is the shared vocabulary's word for it, and ``field`` carries the
    relationship attribute the reference came through — a relationship *is* a field
    of the referencing record, so this is the same "which field" question the
    field-map cell answers, asked of a reference.

    An orphan does not move ``passed``: a record can be perfectly valid on its own
    terms and still point at a parent nobody emitted, which is exactly why the
    referential pass is a second axis. So this lands in ``failures`` (a problem
    count) without changing ``failed`` (a unit count) — the divergence the shared
    report already documents.
    """
    return ArtifactValidationFailure(
        kind="missing",
        field=orphan.relationship,
        file=orphan.file,
        line=orphan.line,
        errors=[
            f"[{orphan.missing_type_name}] {orphan.missing_qualified_name} is "
            f"referenced through '{orphan.relationship}' by "
            f"{orphan.reference_count} asset(s) in this batch but is not itself "
            f"present"
        ],
    )


def validate_assets_as_artifact(
    path: str | Path | Sequence[str | Path],
    declaration: ModelDeclaration | None = None,
    *,
    for_creation: bool = True,
    check_referential_integrity: bool = True,
    creation_rules: frozenset[AssetCreationRules] = frozenset(),
) -> AssetArtifactReport:
    """The NDJSON x ``ModelSource`` cell: :func:`validate_transformed_dir`, reported
    in the shared shape.

    Reached through :func:`~application_sdk.validation.wrapper.validate_artifact`
    with a :class:`~application_sdk.validation.sources.ModelSource`; the
    :class:`~application_sdk.validation.ndjson.NdjsonValidator` dispatches a model
    declaration here. Callable directly too, which is how the projection is tested
    without standing up the wrapper.

    Args:
        path: A transformed-output directory (e.g. ``.../transformed``) or file,
            or a sequence of them read as one batch (see
            :func:`validate_transformed_dir`).
        declaration: The resolved model declaration. Accepted for the
            :class:`~application_sdk.validation.protocols.FormatValidator` shape and
            for the model check; ``None`` skips that check, for a direct caller with
            no declaration to hand.
        for_creation: Passed through to each asset's ``.validate()``.
        check_referential_integrity: Run the referential (orphan) second pass.
            Defaults on, as the upload hook has always run it: extracts and
            transforms are full by design, so the batch is complete and the pass is
            accurate.
        creation_rules: Extra create-time checks, passed through to
            :func:`validate_transformed_dir`.

    Returns:
        An :class:`AssetArtifactReport`. ``absent`` when the scan found no records at
        all — the same answer the field-map arm gives, because "zero records checked"
        reported as ``clean`` is the exact failure this capability exists to remove.
        :func:`asset_validation_event_fields` still projects that to ``clean`` on the
        legacy event, whose outcome vocabulary shipped as clean/flagged only.
    """
    if declaration is not None and not supports_asset_model(declaration.model):
        # Unreachable through the wrapper, which honours ``supports``. Guarded for
        # the direct caller: decoding with the wrong decoder would report the whole
        # artifact as a data defect.
        name = getattr(declaration.model, "__name__", type(declaration.model).__name__)
        return AssetArtifactReport(
            verdict=OUTCOME_ABSENT,
            reason=(
                f"the ndjson x model cell delegates to pyatlan_v9 assets; "
                f"{name} is not one"
            ),
        )

    assets = validate_transformed_dir(
        path,
        for_creation=for_creation,
        check_referential_integrity=check_referential_integrity,
        creation_rules=creation_rules,
    )

    if assets.total == 0:
        return AssetArtifactReport(
            verdict=OUTCOME_ABSENT,
            reason=f"no ndjson records found at {path}",
            assets=assets,
        )

    return _project(assets)


def _project(assets: AssetValidationReport) -> AssetArtifactReport:
    """Build the shared-shape report over an asset report, bounded the same way.

    Samples go through :meth:`ArtifactValidationReport.add_failure` in the order
    the unbounded projection listed them — record failures, then orphans — so the
    shared report keeps exactly the first ``_RETAINED_FAILURES`` of that list. What
    the asset report only counted is carried across by kind, so every shared count
    equals the asset report's: ``undecodable`` is ``undeserializable``,
    ``invalid`` the rest of :attr:`AssetValidationReport.failed`, ``missing``
    :attr:`AssetValidationReport.orphan_count`.
    """
    report = AssetArtifactReport(
        total=assets.total, passed=assets.passed, assets=assets
    )
    for failure in assets.failures:
        report.add_failure(_as_record_failure(failure))
    _carry_dropped(report, "invalid", assets.dropped_failures.get(_FAILURE_INVALID, 0))
    _carry_dropped(
        report,
        "undecodable",
        assets.dropped_failures.get(_FAILURE_UNDESERIALIZABLE, 0),
    )
    for orphan in assets.orphans:
        report.add_failure(_as_reference_failure(orphan))
    _carry_dropped(report, "missing", assets.dropped_orphans)
    return report


def _carry_dropped(
    report: ArtifactValidationReport, kind: ArtifactFailureKind, count: int
) -> None:
    """Count ``count`` failures of ``kind`` the asset report did not keep."""
    if count:
        report.dropped_failures[kind] = report.dropped_failures.get(kind, 0) + count


# ---------------------------------------------------------------------------
# The shipped ASSET_VALIDATION_EVENT projection
# ---------------------------------------------------------------------------
#
# Moved here verbatim from ``app.base`` by FND-690, so the event and the check that
# feeds it live in one module. **Nothing about the emitted row changed in that
# move** — same event name, same attribute keys, same row keys and key order inside
# the matrix, same caps. ``tests/unit/validation/test_asset_event.py`` pins all of
# it against a golden payload precisely so a later refactor cannot quietly reword a
# string a dashboard matches on.
#
# FND-3495 added one attribute, ``asset_validation_summary`` — additive only; every
# pre-existing key and value is untouched.

ASSET_VALIDATION_MATRIX_ERROR_MAXLEN: Final = 300
"""Per-row error message cap (chars). pyatlan_v9 ``.validate()`` messages can be
long; truncate so a single row cannot bloat the ClickHouse attribute."""


def asset_validation_matrix_json(
    report: AssetValidationReport,
    *,
    max_items: int = ASSET_VALIDATION_MAX_ITEMS_PER_AXIS,
) -> str:
    """Compact per-failure matrix for the outcome event, as one JSON string.

    Lands as a single ``LogAttributes`` value in ClickHouse so connector-pulse can
    ``JSONExtract`` the per-failure detail against workflow outcomes with no schema
    change (mirrors the preflight gate's ``check_matrix``). Small fixed fields only,
    bounded to ``max_items`` rows **per axis** — the headline counts on the event
    carry the full totals, and the human-readable ``format_report()`` still rides in
    the WARNING body for flagged runs.

    Not internally guarded (``msgspec.json.encode`` can raise): the emitting hook wraps the
    whole emit in ``try/except``, so a raise here is caught there and never blocks
    the handoff.
    """
    rows: list[dict[str, object]] = []
    for f in report.failures[:max_items]:
        rows.append(
            {
                "kind": "undeserializable" if f.deserialize_error else "invalid",
                "type_name": f.type_name,
                "qualified_name": f.qualified_name,
                "error": (f.errors[0] if f.errors else "")[
                    :ASSET_VALIDATION_MATRIX_ERROR_MAXLEN
                ],
                "file": f.file,
                "line": f.line,
            }
        )
    for o in report.orphans[:max_items]:
        rows.append(
            {
                "kind": "orphan",
                "type_name": o.missing_type_name,
                "qualified_name": o.missing_qualified_name,
                "relationship": o.relationship,
                "reference_count": o.reference_count,
                "file": o.file,
                "line": o.line,
            }
        )
    return msgspec.json.encode(rows).decode()


ASSET_VALIDATION_SUMMARY_MAX_ROWS: Final = 100
"""Row cap for the ``asset_validation_summary`` attribute. Rows are distinct
``(kind, type_name, detail)`` keys, which the schema bounds (types x checks), so a
real batch sits far below this; the cap only guards a pathological one. Dropped
rows fold into one trailing ``kind="truncated"`` row so the counts still add up."""

# pyatlan_v9's generated ``.validate()`` collects every message and raises one
# ``ValueError(f"{Type} validation failed: {errors}")`` — so ``str(exc)`` is the
# repr of a list. Every generated validator uses exactly four message shapes:
# "<field> is required", "<field> is required for creation",
# "one of <a>, <b> is required for creation" and
# "<field> '<value>' does not match expected pattern: <regex>". The rule key keeps
# only the check and the field name, never ``<value>``, so the summary carries no
# record data and stays low-cardinality.
_VALIDATE_BUNDLE = re.compile(r"^\w+ validation failed: (\[.*\])\Z", re.DOTALL)
_REQUIRED = re.compile(r"^(\w+) is required( for creation)?\Z")
_ONE_OF_REQUIRED = re.compile(r"^one of ((?:\w+, )*\w+) is required( for creation)?\Z")
_PATTERN_MISMATCH = re.compile(
    r"^(\w+) '.*' does not match expected pattern: ", re.DOTALL
)
_CONNECTION_PREFIX = re.compile(
    r"^(\w+)(?: reference)? '.*' lacks its connection prefix ", re.DOTALL
)
"""The SDK's own connection-prefix messages (see :func:`_connection_prefix_errors`)."""
_RULE_OTHER: Final = "other"


def _validation_rule(message: str) -> str:
    """Map one ``.validate()`` message to a stable, value-free rule key."""
    if match := _REQUIRED.match(message):
        check = "required_for_creation" if match.group(2) else "required"
        return f"{check}:{match.group(1)}"
    if match := _ONE_OF_REQUIRED.match(message):
        check = "one_of_required_for_creation" if match.group(2) else "one_of_required"
        return f"{check}:{match.group(1).replace(', ', '|')}"
    if match := _PATTERN_MISMATCH.match(message):
        return f"pattern:{match.group(1)}"
    if match := _CONNECTION_PREFIX.match(message):
        return f"connection_prefix:{match.group(1)}"
    return _RULE_OTHER


@functools.lru_cache(maxsize=4096)
def _validation_rules(error: str) -> tuple[str, ...]:
    """Split one ``AssetValidationFailure.errors`` entry into its rule keys.

    Cached: bundles of "is required" messages carry no record values, so the same
    string repeats for every asset of a type that misses the same fields. The list
    is read back with ``ast.literal_eval`` — a literal parser, not evaluation — and
    anything that is not the expected bundle is classified as one message.
    """
    messages: list[object] = [error]
    if match := _VALIDATE_BUNDLE.match(error):
        try:
            parsed = ast.literal_eval(match.group(1))
        except (  # conformance: ignore[E009] per-record fallback; surfaces as the "other" summary row, and a log here would fire once per failing asset
            ValueError,
            SyntaxError,
            MemoryError,
            RecursionError,
        ):
            parsed = None
        if isinstance(parsed, list):
            messages = parsed
    rules = (
        _validation_rule(message) if isinstance(message, str) else _RULE_OTHER
        for message in messages
    )
    return tuple(dict.fromkeys(rules))


def asset_validation_summary_json(
    report: AssetValidationReport,
    *,
    max_rows: int = ASSET_VALIDATION_SUMMARY_MAX_ROWS,
) -> str:
    """Complete per-(kind, type, detail) failure counts for the outcome event.

    The matrix is a bounded sample of individual failures; this is the aggregate
    over **every** failure in the batch — the kept samples plus
    :attr:`AssetValidationReport.dropped_summary`, the tally of the rest — so a fleet query can answer "which asset
    types fail which checks, how often" without the sample cap. One JSON array, each
    row ``{"kind", "type_name", "detail", "count"}``:

    * ``kind="invalid"`` — ``detail`` is a rule key such as
      ``required_for_creation:schema_qualified_name`` or ``pattern:qualified_name``
      (``other`` for a message outside pyatlan_v9's known shapes); ``count`` is the
      number of assets that broke that rule. An asset breaking several rules counts
      once in each, so these counts can sum past ``assets_invalid``.
    * ``kind="undeserializable"`` — ``detail`` is ``decode:<reason>`` (see
      :attr:`AssetValidationFailure.decode_reason`); ``count`` is records.
    * ``kind="orphan"`` — ``type_name`` is the *missing* target's type and
      ``detail`` the relationship it was referenced through; ``count`` is distinct
      missing targets and ``references`` the references to them.

    Rows are ordered by ``count`` descending (ties by key, so output is stable).
    Past ``max_rows`` the rest fold into one ``kind="truncated"`` row carrying their
    summed ``count`` and the summed ``references`` of any orphan groups among them,
    so both totals survive the cap. Like the matrix, this is not internally guarded; the emitting
    hook's ``try/except`` owns that.
    """
    counts: collections.Counter[_SummaryKey] = collections.Counter()
    references: collections.Counter[_SummaryKey] = collections.Counter()
    # The kept samples, then what was only counted: together, every failure.
    for failure in report.failures:
        for key in _failure_summary_key(failure):
            counts[key] += 1
    for orphan in report.orphans:
        key = _orphan_summary_key(orphan)
        counts[key] += 1
        references[key] += orphan.reference_count
    for key, (count, refs) in report.dropped_summary.items():
        counts[key] += count
        references[key] += refs
    overflow_count, overflow_references = report.dropped_summary_overflow

    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    rows: list[dict[str, object]] = []
    for (kind, type_name, detail), count in ordered[:max_rows]:
        row: dict[str, object] = {
            "kind": kind,
            "type_name": type_name,
            "detail": detail,
            "count": count,
        }
        if kind == "orphan":
            row["references"] = references[kind, type_name, detail]
        rows.append(row)
    dropped = ordered[max_rows:]
    if dropped or overflow_count:
        rows.append(
            {
                "kind": "truncated",
                "type_name": "",
                "detail": "",
                # Failures the report could not key (past its summary-key cap)
                # are truncated too, so they land in the same row.
                "count": sum(count for _, count in dropped) + overflow_count,
                # Orphan groups past the cap still carry references; without this
                # the batch's reference total would be under-reported.
                "references": sum(
                    references[key] for key, _ in dropped if key[0] == "orphan"
                )
                + overflow_references,
            }
        )
    return msgspec.json.encode(rows).decode()


@dataclass(frozen=True)
class AssetBatchScope:
    """How one validated hand-off was assembled — context the report cannot know.

    Without it an orphan count cannot be read: the same number means something
    different for one ``upload`` of a single file, and for an ``upload_refs`` fan-in
    whose parts were validated together.
    """

    upload_kind: typing.Literal["upload", "upload_refs"]
    """Which framework task delivered the batch."""
    parts_validated: int
    """Local paths validated together as one batch."""
    parts_not_local: int
    """Declared transformed parts absent from this pod (streamed from the store),
    which turn the orphan pass off — see ``assets_referential_check``."""


def asset_validation_event_fields(
    report: AssetValidationReport,
    *,
    app_name: str,
    max_items: int = ASSET_VALIDATION_MAX_ITEMS_PER_AXIS,
    scope: AssetBatchScope | None = None,
) -> dict[str, str | int]:
    """Build ``ASSET_VALIDATION_EVENT``'s attribute map from an asset report.

    The single mapping site from report to telemetry, so the emitter cannot drift
    from the allowlist — every key returned here is in
    ``logger_adaptor._KNOWN_EXTRA_KEYS``, and a key absent from that allowlist is
    dropped by ``_build_extra_dict`` and silently never reaches OTLP.

    **Every string here is a shipped contract.** The keys, the two ``outcome``
    values and the matrix's own row keys are matched verbatim by dashboards and
    alert rules, so this map is pinned against a golden payload in
    ``tests/unit/validation/test_asset_event.py`` rather than merely exercised.

    Two details are load-bearing and deliberately preserved from the pre-wrapper
    emitter:

    * ``assets_invalid`` is reported **disjointly** from
      ``assets_undeserializable``. ``AssetValidationReport.failed`` counts the
      undeserializable records too, so they are subtracted out — matching the
      headline in ``format_report()``.
    * ``outcome`` is ``clean``/``flagged`` and nothing else. The shared artifact
      report has five outcomes, but this event shipped with two, and widening the
      vocabulary of a field dashboards group by is a breaking change dressed as an
      improvement. A scan that found nothing to read reports ``clean`` here and
      ``absent`` on the shared report.

    Args:
        report: The scan's findings in the asset vocabulary — i.e.
            :attr:`AssetArtifactReport.assets`.
        app_name: Emitting app, carried as the already-allowlisted ``app_name``.
        max_items: Row cap per axis for the matrix; shared with ``format_report``.
        scope: How the batch was assembled. The upload hook always passes it;
            without it the three ``assets_upload_kind`` / ``assets_parts_*`` keys
            are omitted rather than guessed.

    Returns:
        Keyword arguments for the ``ASSET_VALIDATION_EVENT`` log call.
    """
    return {
        "outcome": "clean" if report.ok else "flagged",
        "app_name": app_name,
        "assets_total": report.total,
        "assets_passed": report.passed,
        "assets_invalid": report.failed - report.undeserializable,
        "assets_orphaned": report.orphan_count,
        "assets_undeserializable": report.undeserializable,
        ASSET_VALIDATION_MATRIX_KEY: asset_validation_matrix_json(
            report, max_items=max_items
        ),
        ASSET_VALIDATION_SUMMARY_KEY: asset_validation_summary_json(report),
        "assets_referential_check": report.referential_check,
        **(
            {}
            if scope is None
            else {
                "assets_upload_kind": scope.upload_kind,
                "assets_parts_validated": scope.parts_validated,
                "assets_parts_not_local": scope.parts_not_local,
            }
        ),
    }


ASSET_VALIDATION_REPORT_LINE_MAXLEN: Final = 1000
"""Per-line cap (chars) on the report text the isolated scan returns. A line of
``format_report()`` embeds the record's own ``qualifiedName`` and every message
``.validate()`` produced for it, which can quote record values — so ``max_items``
bounds the lines but not their length."""


def _bounded_report(text: str, *, max_items: int) -> str:
    """Cap ``format_report()`` text by line length and line count.

    ``format_report(max_items=n)`` emits at most ``2n + 4`` lines (headline, ``n``
    failures, ``n`` orphans, three overflow lines), unless a message itself contains
    newlines. Past that many lines the rest are counted, not carried, so the text
    is bounded by ``max_items`` alone.
    """
    lines = text.split("\n")
    max_lines = 2 * max_items + 4
    kept = [
        line
        if len(line) <= ASSET_VALIDATION_REPORT_LINE_MAXLEN
        else line[:ASSET_VALIDATION_REPORT_LINE_MAXLEN] + " ... [truncated]"
        for line in lines[:max_lines]
    ]
    if len(lines) > max_lines:
        kept.append(f"  ... and {len(lines) - max_lines} more report lines")
    return "\n".join(kept)


@dataclass(frozen=True)
class AssetValidationOutcome:
    """What an isolated upload-validation scan sends back to the worker: bounded.

    Before FND-6146 :class:`AssetArtifactReport` carried every failure twice (the
    asset list and its shared-shape projection), so pickling it from the isolated
    child back into the Temporal worker re-created the whole batch's findings there
    — about 250 B per failing record, ~0.9 GiB at a million. Both lists are now
    capped samples, so the report itself is bounded; this outcome is smaller still,
    because the upload hook needs no per-failure objects at all. It carries only
    what the hook emits:
    the ``ASSET_VALIDATION_EVENT`` attribute map (counts plus the row-capped matrix
    and the per-type/per-rule summary) and the capped ``format_report()`` text, all
    built in the child by :func:`summarize_asset_validation`. Its size depends on
    the row caps, not on how many records failed (FND-4088).

    The event's attribute map is carried exactly as
    :func:`asset_validation_event_fields` builds it, because it is a shipped
    contract. Its matrix rows carry record values (``qualified_name``,
    ``type_name``, ``file``) at full length. The worker logs those bytes either
    way, so building the map in the child does not change what the worker must
    hold. The report text is not part of the event, so it is capped further: each
    line at :data:`ASSET_VALIDATION_REPORT_LINE_MAXLEN` chars and the number of
    lines by ``max_items``.
    """

    event_fields: dict[str, str | int] | None
    """``ASSET_VALIDATION_EVENT``'s attribute map, from
    :func:`asset_validation_event_fields`. ``None`` when the scan resolved to an
    outcome without asset-vocabulary counts (a plain report from the wrapper), so
    the caller can say so instead of emitting fabricated zeros."""
    flagged_report: str = ""
    """``format_report()`` capped to ``max_items`` per axis, with each line capped at
    :data:`ASSET_VALIDATION_REPORT_LINE_MAXLEN` chars, when the batch is flagged; ""
    when it is clean or has no counts."""
    outcome: str = ""
    """The wrapper's outcome when :attr:`event_fields` is ``None``; "" otherwise."""
    reason: str = ""
    """The wrapper's reason when :attr:`event_fields` is ``None``; "" otherwise."""

    @property
    def flagged(self) -> bool:
        """True when the batch had findings on any axis."""
        return bool(self.flagged_report)


def summarize_asset_validation(
    scan: Callable[..., ArtifactValidationReport],
    *args: object,
    app_name: str,
    scope: AssetBatchScope | None = None,
    max_items: int = ASSET_VALIDATION_MAX_ITEMS_PER_AXIS,
    **kwargs: object,
) -> AssetValidationOutcome:
    """Run ``scan(*args, **kwargs)`` and reduce its report to the bounded outcome.

    Meant to run *inside* the isolated child — module-level so it pickles by
    reference — so the full report is built, projected and dropped there and only
    an :class:`AssetValidationOutcome` crosses back into the worker. ``scan`` is
    the cell to run: :func:`~application_sdk.validation.wrapper.validate_artifact`
    for one part, :func:`validate_assets_as_artifact` for a fanned-in batch. It is
    a parameter, not a hard-coded call, so the caller decides which cell runs and
    that choice is what crosses the process boundary.

    Args:
        scan: Returns an :class:`~application_sdk.validation.artifacts.ArtifactValidationReport`;
            an :class:`AssetArtifactReport` carries the asset counts.
        *args: Positional arguments for ``scan``.
        app_name: Passed to :func:`asset_validation_event_fields`.
        scope: Passed to :func:`asset_validation_event_fields`.
        max_items: Row cap per axis, shared by the matrix and ``format_report()``.
        **kwargs: Keyword arguments for ``scan``.

    Returns:
        The event's attribute map and, when flagged, the capped report text; or the
        wrapper's outcome and reason when the report carries no asset counts.
    """
    report = scan(*args, **kwargs)
    if not isinstance(report, AssetArtifactReport):
        return AssetValidationOutcome(
            event_fields=None, outcome=report.outcome, reason=report.reason
        )
    assets = report.assets
    return AssetValidationOutcome(
        event_fields=asset_validation_event_fields(
            assets, app_name=app_name, max_items=max_items, scope=scope
        ),
        flagged_report=(
            ""
            if assets.ok
            else _bounded_report(
                assets.format_report(max_items=max_items), max_items=max_items
            )
        ),
    )
