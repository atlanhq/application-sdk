"""Lineage coverage taxonomy: closed SDK enums, reason leaves, app subclasses.

Modelled on the AppErrors hierarchy (ADR-0013). The SDK owns the closed sets:

* :class:`ReasonCategory`: why lineage is missing, low cardinality. The only
  reason-derived value allowed as a metric label.
* :class:`GapCategory`: which stage owns the gap. The source, the app's own
  processing, or the asset lookup that resolves refs after the app.
* :class:`Verdict`: the per-asset answer.

A reason is a class, not a string. The SDK ships two levels:

* a **generic reason** per :class:`ReasonCategory` (``ParserFailure``,
  ``LookupMiss``, ...), and
* **sub-reasons**: connector-agnostic refinements of one
  (``CustomSqlParserFailure``, ``UpstreamNotInAtlan``, ...).

An app subclasses the closest of either and gives it its own ``code``::

    class DatasourceHasNoUpstreamTables(NoUpstreamTables):
        code = "DATASOURCE_HAS_NO_UPSTREAM_TABLES"
        description = "The Metadata API returned no upstream tables"
        customer_message = "Check the crawler user can see the connections."

``category``, ``gap`` and ``expected`` are inherited unless the subclass
overrides them, the same way an AppError leaf subclass inherits ``category``
and may pin ``audience``. Apps cannot add a category or a gap: those are SDK
changes, so coverage aggregates across the fleet.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from enum import StrEnum
from typing import ClassVar

from application_sdk.observability.logger_adaptor import get_logger

_logger = get_logger(__name__)

__all__ = [
    "AssetNotFound",
    "BiDefinitionUnavailable",
    "BiReferenceAmbiguous",
    "BiReferenceUnresolved",
    "BiUpstreamExcludedByFilter",
    "BiUpstreamNotExtracted",
    "LookupMiss",
    "ColumnProcessNullQualifiedName",
    "ConnectorLimitation",
    "CustomSqlEmptyQuery",
    "CustomSqlNoTablesParsed",
    "CustomSqlParserFailure",
    "CustomSqlTableUnparsed",
    "EdgeBuildFailed",
    "GapCategory",
    "GenericConnectionType",
    "LineageDisabledBySetting",
    "LineageReason",
    "MissingMetadata",
    "NoSearchableDialect",
    "NoUpstreamData",
    "NoUpstreamTables",
    "NonSqlSource",
    "ObservabilityDisabled",
    "ParserFailure",
    "ProcessMappingFailure",
    "ReasonCategory",
    "ReasonRegistry",
    "RelationshipFallback",
    "SDK_REASONS",
    "TemplatedSqlUnresolved",
    "UninstrumentedPath",
    "UnsupportedSourceFeature",
    "UpstreamFiltered",
    "UpstreamIdentityTooSparse",
    "UpstreamNotInAtlan",
    "UpstreamTableNameMissing",
    "Verdict",
]


_CODE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]*$")

#: Every reason class defined so far, by the top-level package that defines it
#: (``app`` for a connector app, ``application_sdk`` for the SDK's own). Filled
#: by :meth:`LineageReason.__init_subclass__`; read by
#: :meth:`ReasonRegistry.for_package`.
_DECLARED: dict[str, list[type[LineageReason]]] = {}


class ReasonCategory(StrEnum):
    """Why lineage is missing. Frozen at twelve.

    Each member is a metric-label value, so growing the set is a reviewed SDK
    change. ``LOOKUP_MISS`` is the asset lookup finding no match for a ref
    (application-sdk#2204 called it ``CACHE_MISS``, from before the lookup).
    """

    PARSER_FAILURE = "PARSER_FAILURE"
    ASSET_NOT_FOUND = "ASSET_NOT_FOUND"
    LOOKUP_MISS = "LOOKUP_MISS"
    UNSUPPORTED_SOURCE_FEATURE = "UNSUPPORTED_SOURCE_FEATURE"
    MISSING_METADATA = "MISSING_METADATA"
    NO_UPSTREAM_DATA = "NO_UPSTREAM_DATA"
    NO_SEARCHABLE_DIALECT = "NO_SEARCHABLE_DIALECT"
    PROCESS_MAPPING_FAILURE = "PROCESS_MAPPING_FAILURE"
    CONNECTOR_LIMITATION = "CONNECTOR_LIMITATION"
    RELATIONSHIP_FALLBACK = "RELATIONSHIP_FALLBACK"
    OBSERVABILITY_DISABLED = "OBSERVABILITY_DISABLED"
    UNINSTRUMENTED_PATH = "UNINSTRUMENTED_PATH"


class GapCategory(StrEnum):
    """Which stage owns a gap."""

    SOURCE = "SOURCE"
    """The source system returned too little to build the edge."""
    PROCESSING = "PROCESSING"
    """The app could not turn what it got into lineage (parse, dialect, mapping)."""
    ASSET_RESOLUTION = "ASSET_RESOLUTION"
    """A ref the app emitted could not be matched to an asset in Atlan."""


class Verdict(StrEnum):
    """The per-asset answer."""

    VALID = "VALID"
    INVALID = "INVALID"
    """Lineage exists but is incomplete, or may point at the wrong asset."""
    MISSING = "MISSING"
    VALID_NONE = "VALID_NONE"
    """No lineage, and none is expected (a file source, a customer setting)."""
    PENDING = "PENDING"
    """Refs were handed to the asset lookup and its outcome is not known yet."""


class LineageReason:
    """Base for every lineage reason. Record a leaf or a subclass, never this.

    Reasons are classes and are never instantiated: everything about a reason
    is fixed per class (a ClassVar), as ADR-0013 does for error codes. Every
    class declares its own ``code``. Two classes share a code only when one
    restates the other: an app subclassing an SDK reason under the same code to
    change its wording (see :class:`ReasonRegistry`).

    Attributes:
        code: Unique, UPPER_SNAKE. Recorded per asset; never a metric label.
        category: The closed :class:`ReasonCategory` it aggregates to.
        gap: The stage that owns the gap, or ``None`` when it has no owner
            (an uninstrumented path, observability switched off).
        expected: ``True`` when no lineage is the correct outcome. The asset
            is then :attr:`Verdict.VALID_NONE`, not :attr:`Verdict.MISSING`.
        description: One line for support.
        customer_message: What a customer can be told, or ``None``.
    """

    code: ClassVar[str]
    category: ClassVar[ReasonCategory]
    gap: ClassVar[GapCategory | None]
    expected: ClassVar[bool] = False
    description: ClassVar[str] = ""
    customer_message: ClassVar[str | None] = None
    funnel: ClassVar[str | None] = None
    """Overrides the category's funnel bucket with a ``FunnelBucket`` code (see
    ``_funnel.py``); ``""`` means no bucket. Provisional: the codes are private
    until the funnel stages are calibrated (ADR-0024)."""

    def __new__(cls, *args: object, **kwargs: object) -> LineageReason:
        raise TypeError(
            f"{cls.__name__} is a reason class; record the class itself, "
            "do not instantiate it"
        )

    def __init_subclass__(cls, register: bool = True, **kwargs: object) -> None:
        """Check the class and, unless ``register=False``, list it under its
        package so :meth:`ReasonRegistry.for_package` finds it. ``False`` is
        for a class rebuilt from a saved definition, which stands in for one
        that is already declared somewhere else."""
        super().__init_subclass__(**kwargs)
        code = cls.__dict__.get("code")
        if not isinstance(code, str) or not _CODE_PATTERN.match(code):
            raise TypeError(
                f"{cls.__name__} must declare its own UPPER_SNAKE `code`; got {code!r}"
            )
        if not isinstance(getattr(cls, "category", None), ReasonCategory):
            raise TypeError(f"{cls.__name__}.category must be a ReasonCategory")
        gap = getattr(cls, "gap", None)
        if gap is not None and not isinstance(gap, GapCategory):
            raise TypeError(f"{cls.__name__}.gap must be a GapCategory or None")
        if register:
            package = str(cls.__module__ or "").partition(".")[0]
            _DECLARED.setdefault(package, []).append(cls)

    @classmethod
    def verdict(cls) -> Verdict:
        """The verdict an asset with no lineage gets for this reason."""
        return Verdict.VALID_NONE if cls.expected else Verdict.MISSING


# ── Generic reasons: one per ReasonCategory ─────────────────────────────────


class ParserFailure(LineageReason):
    code = "PARSER_FAILURE"
    category = ReasonCategory.PARSER_FAILURE
    gap = GapCategory.PROCESSING
    description = "The app could not parse the source's definition"


class AssetNotFound(LineageReason):
    code = "ASSET_NOT_FOUND"
    category = ReasonCategory.ASSET_NOT_FOUND
    gap = GapCategory.SOURCE
    description = "An asset the source referenced is not in this extract"


class LookupMiss(LineageReason):
    code = "LOOKUP_MISS"
    category = ReasonCategory.LOOKUP_MISS
    gap = GapCategory.ASSET_RESOLUTION
    description = "The asset lookup found no single match for a ref"


class UnsupportedSourceFeature(LineageReason):
    code = "UNSUPPORTED_SOURCE_FEATURE"
    category = ReasonCategory.UNSUPPORTED_SOURCE_FEATURE
    gap = GapCategory.PROCESSING
    description = "The source uses a feature the app does not support"


class MissingMetadata(LineageReason):
    code = "MISSING_METADATA"
    category = ReasonCategory.MISSING_METADATA
    gap = GapCategory.SOURCE
    description = "The source omitted a field the edge needs"


class NoUpstreamData(LineageReason):
    code = "NO_UPSTREAM_DATA"
    category = ReasonCategory.NO_UPSTREAM_DATA
    gap = GapCategory.SOURCE
    description = "The source returned no upstream for this asset"


class NoSearchableDialect(LineageReason):
    code = "NO_SEARCHABLE_DIALECT"
    category = ReasonCategory.NO_SEARCHABLE_DIALECT
    gap = GapCategory.PROCESSING
    description = "No upstream has a connection type to resolve against"


class ProcessMappingFailure(LineageReason):
    code = "PROCESS_MAPPING_FAILURE"
    category = ReasonCategory.PROCESS_MAPPING_FAILURE
    gap = GapCategory.PROCESSING
    description = "The app could not map the asset to its Process"


class ConnectorLimitation(LineageReason):
    code = "CONNECTOR_LIMITATION"
    category = ReasonCategory.CONNECTOR_LIMITATION
    gap = GapCategory.PROCESSING
    description = "The connector does not build this lineage by design"


class RelationshipFallback(LineageReason):
    code = "RELATIONSHIP_FALLBACK"
    category = ReasonCategory.RELATIONSHIP_FALLBACK
    gap = GapCategory.PROCESSING
    description = "Lineage fell back to a relationship instead of a Process"


class ObservabilityDisabled(LineageReason):
    code = "OBSERVABILITY_DISABLED"
    category = ReasonCategory.OBSERVABILITY_DISABLED
    gap = None
    description = "Coverage tracking was off for this run"


class UninstrumentedPath(LineageReason):
    code = "UNINSTRUMENTED_PATH"
    category = ReasonCategory.UNINSTRUMENTED_PATH
    gap = None
    description = "Registered, but no code path recorded lineage or a reason"


# ── Sub-reasons: connector-agnostic refinements of a generic reason ─────────


class CustomSqlParserFailure(ParserFailure):
    code = "CUSTOM_SQL_PARSER_FAILURE"
    description = "Parsing the custom SQL threw an exception"
    customer_message = "Atlan could not parse this asset's custom SQL."


class CustomSqlTableUnparsed(ParserFailure):
    code = "CUSTOM_SQL_TABLE_UNPARSED"
    description = "A table the SQL parser returned had no database, schema or name"


class CustomSqlNoTablesParsed(ParserFailure):
    code = "CUSTOM_SQL_NO_TABLES_PARSED"
    description = "The custom SQL parsed but yielded no usable tables"


class CustomSqlEmptyQuery(MissingMetadata):
    code = "CUSTOM_SQL_EMPTY_QUERY"
    description = "The source returned the custom SQL empty"
    customer_message = "The source returned this asset's custom SQL empty."


class UpstreamTableNameMissing(MissingMetadata):
    code = "UPSTREAM_TABLE_NAME_MISSING"
    description = "The source returned an upstream table without its name"
    customer_message = (
        "The source returned the upstream tables without names, so they could "
        "not be linked."
    )


class UpstreamIdentityTooSparse(MissingMetadata):
    code = "UPSTREAM_IDENTITY_TOO_SPARSE"
    description = "Too few of database, schema and table to emit a resolvable ref"


class NoUpstreamTables(NoUpstreamData):
    code = "NO_UPSTREAM_TABLES"
    description = "The source returned no upstream tables"


class ColumnProcessNullQualifiedName(MissingMetadata):
    code = "COLUMN_PROCESS_NULL_QUALIFIED_NAME"
    # A null qualifiedName on an emitted ColumnProcess is an app bug.
    gap = GapCategory.PROCESSING
    description = "A column edge had a null qualifiedName, so it was dropped"


class NonSqlSource(ConnectorLimitation):
    code = "NON_SQL_SOURCE"
    expected = True
    description = "Every upstream is a file or a source with no SQL connector"
    customer_message = (
        "This asset reads only files or sources Atlan has no SQL connector "
        "for, so there is no upstream table to link to."
    )


class GenericConnectionType(UnsupportedSourceFeature):
    code = "GENERIC_CONNECTION_TYPE"
    description = "The upstream is a generic ODBC/JDBC connection; dialect unknown"


class UpstreamNotInAtlan(LookupMiss):
    code = "UPSTREAM_NOT_IN_ATLAN"
    description = "The asset lookup matched no asset for the ref"
    customer_message = (
        "The upstream table is not in Atlan. Crawl the source (or the missing "
        "database or project) to link it."
    )


class UpstreamFiltered(LookupMiss):
    code = "UPSTREAM_FILTERED"
    # JoeStar's ``filtered`` miss: the path exists, but not as a type the ref
    # asked for (its matchTypeNames) or not inside the lookup's scope. Either way
    # the fix is in how the app asks, not a crawl.
    gap = GapCategory.PROCESSING
    description = (
        "The upstream is in Atlan, but the lookup filtered it out: it is under an "
        "asset type the ref did not ask for, or outside the lookup's scope"
    )
    customer_message = (
        "The upstream is in Atlan, but the connector's lookup excluded it. This "
        "needs a connector fix; crawling won't help."
    )


# ── Sub-reasons for BI-internal lineage (dataset -> report -> page, view ->
# explore -> tile -> dashboard, and their fields). Designed across Tableau,
# Power BI and Looker; each names a failure all three can hit.


class BiDefinitionUnavailable(MissingMetadata):
    code = "BI_DEFINITION_UNAVAILABLE"
    description = (
        "The source didn't return the definition this lineage is built from "
        "(a report definition, a LookML project)"
    )
    customer_message = (
        "Atlan couldn't read the definition this asset's lineage comes from. Check "
        "the crawler can read the report or project definitions."
    )


class BiUpstreamNotExtracted(AssetNotFound):
    code = "BI_UPSTREAM_NOT_EXTRACTED"
    description = (
        "The BI asset this one is built from (a dataset, model, explore, worksheet "
        "or dashboard) is not in this run's extract"
    )
    customer_message = (
        "The asset this one is built from wasn't extracted in this run. Check the "
        "crawler user can see it."
    )


class BiUpstreamExcludedByFilter(ConnectorLimitation):
    code = "BI_UPSTREAM_EXCLUDED_BY_FILTER"
    expected = True
    description = "The asset this one is built from is outside the workflow's filters"
    customer_message = (
        "The asset this one is built from is excluded by this workflow's filters, "
        "so the link to it isn't built."
    )


class LineageDisabledBySetting(ConnectorLimitation):
    code = "LINEAGE_DISABLED_BY_SETTING"
    expected = True
    description = (
        "A workflow setting or missing optional credential turns this lineage off"
    )
    customer_message = "This lineage is turned off by the workflow's configuration."


class BiReferenceUnresolved(ProcessMappingFailure):
    code = "BI_REFERENCE_UNRESOLVED"
    description = (
        "A reference by name inside the BI model (a field, view or explore) matched "
        "nothing in this run"
    )


class BiReferenceAmbiguous(ProcessMappingFailure):
    code = "BI_REFERENCE_AMBIGUOUS"
    funnel = ""  # no bucket: the edge exists, it may point at the wrong asset
    description = (
        "A reference by name matched more than one asset and the app picked one, "
        "so the edge may point at the wrong asset"
    )


class TemplatedSqlUnresolved(UnsupportedSourceFeature):
    code = "TEMPLATED_SQL_UNRESOLVED"
    description = (
        "The SQL uses template syntax (Liquid, Jinja, parameters) the app can't "
        "render, so it wasn't parsed"
    )
    customer_message = (
        "This asset's SQL uses templating Atlan can't evaluate, so its tables "
        "couldn't be read."
    )


class EdgeBuildFailed(ProcessMappingFailure):
    code = "EDGE_BUILD_FAILED"
    description = "Building this asset's lineage raised an error; the app skipped it"


SDK_REASONS: tuple[type[LineageReason], ...] = (
    ParserFailure,
    AssetNotFound,
    LookupMiss,
    UnsupportedSourceFeature,
    MissingMetadata,
    NoUpstreamData,
    NoSearchableDialect,
    ProcessMappingFailure,
    ConnectorLimitation,
    RelationshipFallback,
    ObservabilityDisabled,
    UninstrumentedPath,
    CustomSqlParserFailure,
    CustomSqlTableUnparsed,
    CustomSqlNoTablesParsed,
    CustomSqlEmptyQuery,
    UpstreamTableNameMissing,
    UpstreamIdentityTooSparse,
    NoUpstreamTables,
    ColumnProcessNullQualifiedName,
    NonSqlSource,
    GenericConnectionType,
    UpstreamNotInAtlan,
    UpstreamFiltered,
    BiDefinitionUnavailable,
    BiUpstreamNotExtracted,
    BiUpstreamExcludedByFilter,
    LineageDisabledBySetting,
    BiReferenceUnresolved,
    BiReferenceAmbiguous,
    TemplatedSqlUnresolved,
    EdgeBuildFailed,
)
"""Every reason the SDK ships: the generic reasons first, then the sub-reasons."""


class ReasonRegistry:
    """Code -> reason class for one app: the SDK's reasons plus the app's own.

    Only needed where a code arrives as a string (a row read back, a call site
    not yet migrated to classes). Unknown codes resolve to
    :class:`UninstrumentedPath` with one warning per code, so a typo shows up
    as uninstrumented rather than silently counting as covered.
    """

    def __init__(self, reasons: Iterable[type[LineageReason]] = ()) -> None:
        self._by_code: dict[str, type[LineageReason]] = {}
        self._warned: set[str] = set()
        #: Codes two classes of one package both declare, where neither
        #: restates the other. Only :meth:`for_package` fills it; building a
        #: registry from an explicit list raises instead.
        self.clashes: list[str] = []
        for reason in (*SDK_REASONS, *reasons):
            self._add(reason)

    def _add(self, reason: type[LineageReason]) -> None:
        if not (isinstance(reason, type) and issubclass(reason, LineageReason)):
            raise TypeError(f"{reason!r} is not a LineageReason subclass")
        existing = self._by_code.get(reason.code)
        if existing is not None and existing is not reason:
            # An app may restate a reason it inherits (its own customer
            # wording, say) by subclassing it under the same code. The
            # category must stay, so counts by category don't move.
            if not (
                issubclass(reason, existing) and reason.category is existing.category
            ):
                raise ValueError(
                    f"Reason code {reason.code!r} is declared by both "
                    f"{existing.__name__} and {reason.__name__}"
                )
        self._by_code[reason.code] = reason

    @classmethod
    def for_package(cls, package: str) -> ReasonRegistry:
        """The SDK's reasons plus every reason class ``package`` has defined.

        ``package`` is a module or package name; its top-level package is what
        counts (``app.lineage.reasons`` and ``app`` are the same). The classes
        must have been imported. Never raises: a class whose code clashes with
        one already listed is left out, named in :attr:`clashes` and warned
        about once. An app's unit test asserts ``clashes`` is empty.
        """
        registry = cls()
        top = str(package or "").partition(".")[0]
        for reason in list(_DECLARED.get(top, ())):
            try:
                registry._add(reason)
            except (TypeError, ValueError):
                registry.clashes.append(reason.code)
                _logger.warning(
                    "Lineage reason code %s is declared twice in %s; keeping the first",
                    reason.code,
                    top,
                )
        return registry

    def get(self, code: str) -> type[LineageReason] | None:
        return self._by_code.get(code)

    def resolve(self, code: str | None) -> type[LineageReason]:
        if code is None:
            return UninstrumentedPath
        reason = self._by_code.get(code)
        if reason is not None:
            return reason
        if code not in self._warned:
            self._warned.add(code)
            _logger.warning(
                "Unregistered lineage reason code %s; counting it as %s",
                code,
                UninstrumentedPath.code,
            )
        return UninstrumentedPath

    def __contains__(self, code: object) -> bool:
        return code in self._by_code

    def __iter__(self) -> Iterator[type[LineageReason]]:
        return iter(self._by_code.values())

    def __len__(self) -> int:
        return len(self._by_code)
