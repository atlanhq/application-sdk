"""Read what the app already wrote for publish and say, per asset, what is there.

Every connector app hands publish the same thing: NDJSON entities with a
``typeName`` and ``attributes.qualifiedName``, and ``Process`` / ``BIProcess`` /
``ColumnProcess`` entities (a spec can name others) whose inputs carry
``arsIdentity`` when the asset lookup still has to resolve them. So the asset list, the Processes and the lookup refs need no code
inside the app's lineage step: they are read from those files afterwards.

The app declares, as data (:class:`CoverageSpec`):

- which asset types should have lineage and how lineage shows for each
  (a Process that outputs the asset, or a relationship attribute on the entity);
- which types are fields, and how a field names its parent;
- the key its recorder calls use, when that is not the qualifiedName.

Two streaming passes. Memory is one small entry per Process output and per
parent asset, plus an 8-byte digest per field that has lineage.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any, BinaryIO

import orjson

from application_sdk.observability.lineage.identity import (
    IDENTITY_SCHEMA_VERSION,
    components_hash,
)
from application_sdk.observability.lineage.taxonomy import (
    GenericConnectionType,
    LineageReason,
    NonSqlSource,
)

__all__ = [
    "SQL_SYSTEM_SCHEMAS",
    "AssetRule",
    "CoverageSpec",
    "DerivedAsset",
    "FieldRule",
    "ReadStats",
    "read_run_output",
]

#: Warehouse system schemas Atlan does not catalog; a ref into one never resolves.
SQL_SYSTEM_SCHEMAS = frozenset({"INFORMATION_SCHEMA", "PG_CATALOG", "SYS"})

#: Entity types that are asset-level lineage, and field-level lineage. The same
#: names the SDK's Atlas test harness counts as lineage processes.
_PROCESS_TYPES = frozenset({"Process", "BIProcess"})
_COLUMN_PROCESS_TYPES = frozenset({"ColumnProcess"})


@dataclass(frozen=True)
class AssetRule:
    """One asset type that should have lineage.

    Args:
        type_name: The entity ``typeName``.
        relationship_attributes: Attributes whose non-empty value is lineage for
            this type (apps that link BI assets by relationship, not Process).
            An asset with a Process output also counts.
        inbound_from: ``(typeName, attribute)`` pairs: an entity of that type
            naming this asset in that attribute is lineage for this asset (an
            embedded datasource naming its workbook, say).
    """

    type_name: str
    relationship_attributes: tuple[str, ...] = ()
    inbound_from: tuple[tuple[str, str], ...] = ()
    #: Entity attributes copied onto the asset (and its row) for the app's own
    #: rules and for readers. Keep these few and small: one copy per asset.
    keep_attributes: tuple[str, ...] = ()


@dataclass(frozen=True)
class FieldRule:
    """A field type rolled up into its parent's row.

    Args:
        type_name: The field entity ``typeName``.
        parent_attributes: Attributes that hold the parent's qualifiedName, tried
            in order (a string, or an object with ``uniqueAttributes``). When
            empty or absent on the entity, the parent is the field's own
            qualifiedName minus its last ``/`` segment.
    """

    type_name: str
    parent_attributes: tuple[str, ...] = ()


def _qualified_name_key(type_name: str, qualified_name: str) -> str:
    return qualified_name


@dataclass(frozen=True)
class CoverageSpec:
    """What an app declares so its output can be read for coverage."""

    app_name: str
    assets: tuple[AssetRule, ...]
    fields: tuple[FieldRule, ...] = ()
    #: Connector types whose refs the asset lookup can resolve. Empty: all can,
    #: except the generic ones. Compared case-insensitively.
    sql_connectors: frozenset[str] = frozenset()
    #: Connector types too generic to resolve (``odbc``, ``jdbc`` and the like).
    #: A ref on one never counts as resolvable. Compared case-insensitively.
    generic_connectors: frozenset[str] = frozenset()
    system_schemas: frozenset[str] = SQL_SYSTEM_SCHEMAS
    #: Entity types read as asset-level and as field-level lineage.
    process_types: frozenset[str] = _PROCESS_TYPES
    column_process_types: frozenset[str] = _COLUMN_PROCESS_TYPES
    #: Whether every Process output is an entity in the same output files. True
    #: for an app whose Processes output its own assets (BI apps): an output
    #: with no entity then means the read was incomplete, and the run is
    #: DEGRADED. Set False for an app whose Processes output assets it does not
    #: write itself (a table in another connection).
    outputs_have_entities: bool = True
    #: The reason for an asset whose refs are all on sources the lookup can't
    #: resolve, and for one on a generic connector. An app may restate either.
    non_sql_reason: type[LineageReason] = NonSqlSource
    generic_reason: type[LineageReason] = GenericConnectionType
    #: Recorder key for an asset: ``(typeName, qualifiedName) -> key``.
    key_for: Callable[[str, str], str] = _qualified_name_key

    def __post_init__(self) -> None:
        # Refs are compared lower-cased (connector) and upper-cased (schema), so
        # the declared sets are stored the same way, however the app spelled
        # them. A spec is built in app code, outside any guard: whatever the app
        # passed (None, a list, one name as a string), this must not raise.
        for name, fold in (
            ("sql_connectors", str.lower),
            ("generic_connectors", str.lower),
            ("system_schemas", str.upper),
            ("process_types", str),
            ("column_process_types", str),
        ):
            object.__setattr__(self, name, _names(getattr(self, name, None), fold))
        # No process types would read every asset as missing: None is the default.
        if not self.process_types:
            object.__setattr__(self, "process_types", _PROCESS_TYPES)
        if not self.column_process_types:
            object.__setattr__(self, "column_process_types", _COLUMN_PROCESS_TYPES)

    def ref_resolvable(self, components: Mapping[str, Any]) -> bool:
        connector = str(components.get("connectorType") or "").lower()
        schema = str(components.get("schemaName") or "").upper()
        if connector in self.generic_connectors:
            return False
        if self.sql_connectors and connector not in self.sql_connectors:
            return False
        return schema not in self.system_schemas


@dataclass
class DerivedAsset:
    """What the output says about one asset. No verdict yet."""

    type_name: str
    qualified_name: str
    name: str | None = None
    processes: int = 0
    process_qualified_name: str | None = None
    inputs: int = 0
    refs: int = 0
    resolvable_refs: int = 0
    ref_connectors: frozenset[str] = frozenset()
    has_relationship: bool = False
    fields_total: int = 0
    fields_with_lineage: int = 0
    fields_pending: int = 0
    column_refs: int = 0
    resolvable_column_refs: int = 0
    attributes: dict[str, Any] = field(default_factory=dict)

    #: Process inputs that name an asset outright (a qualifiedName), as opposed
    #: to a ref the lookup still has to resolve. An input that names nothing
    #: (no qualifiedName, no ref) is in ``inputs`` but in neither count.
    concrete_inputs: int = 0

    @property
    def has_lineage(self) -> bool:
        # A Process whose inputs name nothing links the asset to nothing.
        linked = self.concrete_inputs + self.refs > 0
        return (self.processes > 0 and linked) or self.has_relationship


@dataclass
class ReadStats:
    files: int = 0
    entities: int = 0
    processes: int = 0
    column_processes: int = 0
    refs: int = 0
    unreadable_lines: int = 0
    #: Records that parse but have no usable ``typeName`` or ``qualifiedName``
    #: (publish could not take them either). Counted; not a warning, since an
    #: app's output folder may hold JSON that was never an entity.
    records_without_identity: int = 0
    #: Process outputs that got no row: an undeclared type, or no entity at all.
    process_outputs_without_an_asset: int = 0
    #: Process outputs with no entity of any type in the files read. Above zero
    #: means the entity files were incomplete, so some assets have no row. Not
    #: counted when the spec says outputs need not be entities in these files.
    process_outputs_without_an_entity: int = 0


@dataclass
class _Out:
    processes: int = 0
    first: str | None = None
    inputs: int = 0
    concrete: int = 0
    refs: int = 0
    resolvable: int = 0
    connectors: set[str] = field(default_factory=set)


def _digest(qualified_name: str) -> bytes:
    return hashlib.blake2b(qualified_name.encode("utf-8"), digest_size=8).digest()


def _lines(path: str, stats: ReadStats | None) -> Iterator[dict[str, Any]]:
    with open(path, "rb") as fh:
        for line in fh:
            if not line.strip():
                continue
            try:
                record = orjson.loads(line)
            except orjson.JSONDecodeError:
                if stats is not None:
                    stats.unreadable_lines += 1
                continue
            if isinstance(record, dict):
                yield record
            elif stats is not None:
                # Valid JSON that is not an entity record is as lost as a
                # truncated line.
                stats.unreadable_lines += 1


def _text(value: object) -> str | None:
    """``value`` if it is a non-empty string, else ``None``."""
    return value if isinstance(value, str) and value else None


def _ref_qn(ref: object) -> str | None:
    """The qualifiedName a reference names, however the app wrote it: a bare
    string, ``uniqueAttributes.qualifiedName`` or ``attributes.qualifiedName``."""
    if isinstance(ref, dict):
        for holder in ("uniqueAttributes", "attributes"):
            inner = ref.get(holder)
            if isinstance(inner, dict) and _text(inner.get("qualifiedName")):
                return inner["qualifiedName"]
        return None
    return _text(ref)


def _names_an_asset(ref: object) -> bool:
    """A reference that points at an asset: by qualifiedName or by guid. The
    same rule for a Process input and for a relationship attribute."""
    if _ref_qn(ref):
        return True
    return isinstance(ref, dict) and bool(_text(ref.get("guid")))


def _non_empty(value: object) -> bool:
    """A relationship attribute that names at least one asset."""
    if isinstance(value, dict):
        return _names_an_asset(value)
    if isinstance(value, (list, tuple)):
        return any(_non_empty(item) for item in value)
    return bool(value)


def _names(values: object, fold: Callable[[str], str]) -> frozenset[str]:
    """The declared names as a frozenset, folded for comparison. Never raises:
    ``None`` is empty, one string is one name, a member that is ``None`` is
    dropped and any other member is taken as its string."""
    if values is None:
        return frozenset()
    if isinstance(values, str):
        return frozenset({fold(values)})
    try:
        return frozenset(fold(str(v)) for v in values if v is not None)  # type: ignore[attr-defined]
    except TypeError:
        return frozenset()


def _components(identity: Mapping[str, Any]) -> dict[str, Any]:
    components = identity.get("components")
    return components if isinstance(components, dict) else {}


def _split_inputs(inputs: object) -> tuple[int, list[dict[str, Any]], int]:
    """``(inputs, lookup refs, inputs that name an asset outright)``.

    A ref is an input carrying ``arsIdentity``; a concrete input is any other
    that has a qualifiedName. An input with neither names nothing.
    """
    if not isinstance(inputs, list):
        return 0, [], 0
    identities: list[dict[str, Any]] = []
    concrete = 0
    for item in inputs:
        identity = None
        if isinstance(item, dict):
            attributes = item.get("attributes")
            if isinstance(attributes, dict):
                identity = attributes.get("arsIdentity")
        if isinstance(identity, dict) and identity:
            identities.append(identity)
        elif _names_an_asset(item):
            concrete += 1
    return len(inputs), identities, concrete


def _ref_row(
    target: str, process_qn: str | None, identity: dict[str, Any], resolvable: bool
) -> bytes:
    components = _components(identity)
    return (
        orjson.dumps(
            {
                "qualifiedName": target,
                "processQualifiedName": process_qn,
                "componentsHash": components_hash(components),
                "identityVersion": IDENTITY_SCHEMA_VERSION,
                "components": components,
                "matchTypeNames": identity.get("matchTypeNames"),
                "noMatchAction": identity.get("noMatchAction"),
                "expected": resolvable,
            }
        )
        + b"\n"
    )


class _Scan:
    """State of one read: pass 1 fills it from Processes, pass 2 from entities."""

    def __init__(
        self, spec: CoverageSpec, refs_out: BinaryIO | None, stats: ReadStats
    ) -> None:
        self.spec = spec
        self.refs_out = refs_out
        self.stats = stats
        self.asset_rules = {rule.type_name: rule for rule in spec.assets}
        self.field_rules = {rule.type_name: rule for rule in spec.fields}
        self.outputs: dict[str, _Out] = {}
        # Process outputs not yet seen as an entity of any type (pass 2 clears it).
        self.unseen_outputs: set[str] = set()
        # digest of a field with lineage -> [lookup refs, resolvable lookup refs]
        self.field_lineage: dict[bytes, list[int]] = {}
        # source typeName -> attributes that may name an asset as its lineage
        self.inbound: dict[str, list[str]] = {}
        for rule in spec.assets:
            for source_type, attribute in rule.inbound_from:
                self.inbound.setdefault(source_type, []).append(attribute)
        self.named: set[str] = set()
        self.parents: dict[str, DerivedAsset] = {}
        # parent qn -> [fields, with lineage, pending, column refs, resolvable]
        self.field_counts: dict[str, list[int]] = {}

    # -- pass 1: Process and ColumnProcess ------------------------------------

    def process(self, record: dict[str, Any]) -> None:
        attributes = record.get("attributes")
        attributes = attributes if isinstance(attributes, dict) else {}
        input_count, identities, concrete = _split_inputs(attributes.get("inputs"))
        outputs = attributes.get("outputs")
        outputs = outputs if isinstance(outputs, list) else []
        targets = [t for t in map(_ref_qn, outputs) if t]
        if record.get("typeName") in self.spec.column_process_types:
            self.stats.column_processes += 1
            self._column_process(targets, identities, concrete)
            return
        self.stats.processes += 1
        process_qn = _text(attributes.get("qualifiedName"))
        for target in targets:
            self._process_output(target, process_qn, input_count, concrete, identities)

    def _column_process(
        self, targets: list[str], identities: list[dict[str, Any]], concrete: int
    ) -> None:
        if not identities and not concrete:
            # No input names anything: the field is linked to nothing.
            return
        resolvable = sum(
            self.spec.ref_resolvable(_components(identity)) for identity in identities
        )
        for target in targets:
            counts = self.field_lineage.setdefault(_digest(target), [0, 0])
            counts[0] += len(identities)
            counts[1] += resolvable

    def _process_output(
        self,
        target: str,
        process_qn: str | None,
        input_count: int,
        concrete: int,
        identities: list[dict[str, Any]],
    ) -> None:
        out = self.outputs.get(target)
        if out is None:
            out = self.outputs[target] = _Out()
            self.unseen_outputs.add(target)
        out.processes += 1
        out.first = out.first or process_qn
        out.inputs += input_count
        out.concrete += concrete
        for identity in identities:
            components = _components(identity)
            resolvable = self.spec.ref_resolvable(components)
            out.refs += 1
            out.resolvable += resolvable
            out.connectors.add(str(components.get("connectorType") or "").lower())
            self.stats.refs += 1
            if self.refs_out is not None:
                self.refs_out.write(_ref_row(target, process_qn, identity, resolvable))

    # -- pass 2: every other entity -------------------------------------------

    def entity(self, type_name: object, attributes: object) -> None:
        qualified_name = (
            _text(attributes.get("qualifiedName"))
            if isinstance(attributes, dict)
            else None
        )
        if not isinstance(type_name, str) or not type_name or qualified_name is None:
            # Not an entity publish could take either: counted, not a row.
            self.stats.records_without_identity += 1
            return
        assert isinstance(attributes, dict)
        self.stats.entities += 1
        self.unseen_outputs.discard(qualified_name)
        for attribute in self.inbound.get(type_name, ()):
            value = attributes.get(attribute)
            for item in value if isinstance(value, list) else [value]:
                target = _ref_qn(item)
                if target:
                    self.named.add(target)
        field_rule = self.field_rules.get(type_name)
        if field_rule is not None:
            self._field(field_rule, qualified_name, attributes)
            return
        rule = self.asset_rules.get(type_name)
        if rule is not None:
            self._asset(rule, qualified_name, attributes)

    def _field(
        self, rule: FieldRule, qualified_name: str, attributes: dict[str, Any]
    ) -> None:
        parent = None
        for name in rule.parent_attributes:
            parent = _ref_qn(attributes.get(name))
            if parent:
                break
        parent = parent or qualified_name.rsplit("/", 1)[0]
        counts = self.field_counts.get(parent)
        if counts is None:
            counts = self.field_counts[parent] = [0, 0, 0, 0, 0]
        counts[0] += 1
        lineage = self.field_lineage.get(_digest(qualified_name))
        if lineage is not None:
            counts[1] += 1
            counts[2] += lineage[0] > 0
            counts[3] += lineage[0]
            counts[4] += lineage[1]

    def _asset(
        self, rule: AssetRule, qualified_name: str, attributes: dict[str, Any]
    ) -> None:
        asset = self.parents.get(qualified_name)
        if asset is None:
            asset = self.parents[qualified_name] = DerivedAsset(
                type_name=rule.type_name, qualified_name=qualified_name
            )
        asset.name = asset.name or attributes.get("name")
        for name in rule.keep_attributes:
            if name in attributes and name not in asset.attributes:
                asset.attributes[name] = attributes[name]
        # An app may write one asset in several files (entity, relationships).
        asset.has_relationship = asset.has_relationship or any(
            _non_empty(attributes.get(name)) for name in rule.relationship_attributes
        )

    # -- result ---------------------------------------------------------------

    def assets(self) -> Iterator[DerivedAsset]:
        for qualified_name, asset in self.parents.items():
            if qualified_name in self.named and (
                self.asset_rules[asset.type_name].inbound_from
            ):
                asset.has_relationship = True
            out = self.outputs.pop(qualified_name, None)
            if out is not None:
                asset.processes = out.processes
                asset.process_qualified_name = out.first
                asset.inputs = out.inputs
                asset.concrete_inputs = out.concrete
                asset.refs = out.refs
                asset.resolvable_refs = out.resolvable
                asset.ref_connectors = frozenset(out.connectors)
            counts = self.field_counts.get(qualified_name)
            if counts is not None:
                (
                    asset.fields_total,
                    asset.fields_with_lineage,
                    asset.fields_pending,
                    asset.column_refs,
                    asset.resolvable_column_refs,
                ) = counts
            yield asset
        self.stats.process_outputs_without_an_asset = len(self.outputs)
        if self.spec.outputs_have_entities:
            self.stats.process_outputs_without_an_entity = len(self.unseen_outputs)


def read_run_output(
    paths: Iterable[str],
    spec: CoverageSpec,
    refs_out: BinaryIO | None = None,
    stats: ReadStats | None = None,
) -> Iterator[DerivedAsset]:
    """Yield one :class:`DerivedAsset` per asset of a declared type.

    Args:
        paths: The NDJSON files the app wrote for publish (entities and Processes).
        spec: The app's declaration.
        refs_out: Open binary file; one ref row per lookup ref is written to it.
        stats: Filled in as files are read.
    """
    paths = list(paths)
    stats = stats if stats is not None else ReadStats()
    scan = _Scan(spec, refs_out, stats)
    lineage_types = spec.process_types | spec.column_process_types
    for path in paths:
        stats.files += 1
        for record in _lines(path, stats):
            if _text(record.get("typeName")) in lineage_types:
                scan.process(record)
    for path in paths:
        # Unreadable lines were counted on the first pass.
        for record in _lines(path, None):
            type_name = record.get("typeName")
            if _text(type_name) not in lineage_types:
                scan.entity(type_name, record.get("attributes"))
    yield from scan.assets()
