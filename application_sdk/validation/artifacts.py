"""Format-agnostic artifact validation: the shared outcome surface (ADR-0020).

Data crosses app boundaries as files, and at every hand-off the producer's idea of
the artifact's shape and the consumer's idea of it are independent beliefs that
nothing checks. ``storage/integrity.py`` attests that the bytes read are the bytes
written and is explicit that this proves nothing about the artifact being
*semantically* complete; this is the missing third leg.

This module is the wrapper's **shared** half — the part that is identical no matter
what format the artifact is in or where its declaration came from:

* the logical-type vocabulary declarations are written against;
* the typed declaration a schema source resolves to;
* the outcome vocabulary;
* :class:`ArtifactValidationReport`, the one report shape;
* the bounded drill-down matrix and the outcome-event attribute map.

The two plug-in seams that vary — *where the declaration comes from* and *how a
format is checked* — are :mod:`application_sdk.validation.protocols`. Keeping them
separate is load-bearing: conflating them forces either a dataframe dependency or a
hand-authored field list for the 500-type asset case.

**Dependency floor.** Nothing in this module tree may import ``pyarrow``,
``pandas`` or ``pandera``. A JSON-only caller must never pay for a parquet reader,
and pandera stays test-only (ADR-0020, Option 2) — this is a standing constraint,
not a temporary state. ``tests/unit/validation/test_artifact_dependency_floor.py``
enforces it statically.

**Sync by design.** Nothing here is a coroutine. Validators are plain synchronous
scans so the one caller that needs to stay off the event loop — the activity
interceptor — owns the offload decision (``run_in_thread`` / an isolated child
process) rather than every validator re-deciding it.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal, TypeAlias, final, get_args

import msgspec

from application_sdk.constants import ARTIFACT_VALIDATION_MAX_ITEMS_PER_AXIS
from application_sdk.observability.events import ARTIFACT_VALIDATION_EVENT
from application_sdk.observability.logger_adaptor import (
    ARTIFACT_BOUNDARY_KEY,
    ARTIFACT_CLASSIFICATION_KEY,
    ARTIFACT_ENFORCEMENT_KEY,
    ARTIFACT_FAILED_KEY,
    ARTIFACT_FIELD_KEY,
    ARTIFACT_FIELDS_DECLARED_KEY,
    ARTIFACT_FORMAT_KEY,
    ARTIFACT_MODE_KEY,
    ARTIFACT_PASSED_KEY,
    ARTIFACT_SCHEMA_SOURCE_KEY,
    ARTIFACT_SIDE_KEY,
    ARTIFACT_TOTAL_KEY,
    ARTIFACT_UNDECODABLE_KEY,
    ARTIFACT_UNIT_KEY,
    ARTIFACT_VALIDATION_MATRIX_KEY,
)

__all__ = [
    "ARTIFACT_CLASSIFICATIONS",
    "ARTIFACT_ENFORCEMENTS",
    "ARTIFACT_FIELD_TYPES",
    "ARTIFACT_FIELD_TYPES_EXTENDED",
    "ARTIFACT_FORMATS",
    "ARTIFACT_VALIDATION_EVENT",
    "ARTIFACT_VALIDATION_MODES",
    "ARTIFACT_VALIDATION_OUTCOMES",
    "CLASSIFICATION_ARTIFACT_UNVERIFIABLE",
    "CLASSIFICATION_VALIDATOR_BROKEN",
    "CLASSIFICATION_VERDICT",
    "ENFORCEMENT_BLOCKED",
    "ENFORCEMENT_NONE",
    "ENFORCEMENT_WOULD_BLOCK",
    "FORMAT_NDJSON",
    "FORMAT_PARQUET",
    "MODE_HARD",
    "MODE_OFF",
    "MODE_SOFT",
    "OUTCOME_ABSENT",
    "OUTCOME_CLEAN",
    "OUTCOME_FLAGGED",
    "OUTCOME_NOT_DECLARED",
    "OUTCOME_UNSUPPORTED",
    "UNIT_COLUMN",
    "UNIT_RECORD",
    "ArtifactDeclaration",
    "ArtifactClassification",
    "ArtifactEnforcement",
    "ArtifactFailureKind",
    "ArtifactFieldType",
    "ArtifactFieldTypeExtended",
    "ArtifactFormat",
    "ArtifactValidationFailure",
    "ArtifactValidationMode",
    "ArtifactValidationOutcome",
    "ArtifactValidationReport",
    "DeclaredField",
    "ELEMENT_STEP",
    "FieldPathStep",
    "FieldMapDeclaration",
    "ModelDeclaration",
    "artifact_enforcement",
    "artifact_validation_event_fields",
    "artifact_validation_matrix_json",
    "has_element_step",
    "parse_field_path",
    "artifact_validation_mode",
]


# ---------------------------------------------------------------------------
# The logical-type vocabulary
# ---------------------------------------------------------------------------
#
# The SDK owns the vocabulary; every field that uses it is the app's. Two tiers,
# the second layering additively on the first, mirroring the ``ArtifactFieldType``
# / ``ArtifactFieldTypeExtended`` typealiases the contract toolkit emits: the base
# is a floor every validator must map for every format, while an extension member
# may resolve to "unsupported for this format" without widening that floor.
#
# Each member earns its place against a specific observed failure rather than
# mirroring arrow wholesale. The load-bearing pair is ``string`` vs ``timestamp``:
# a production RCA traced a 73-day frozen lineage marker to one column that had
# become a string where the consumer expected a timestamp, with every workflow in
# the chain reporting success throughout. That single distinction is why this
# capability exists.

ArtifactFieldType = Literal[
    "string",
    "int",
    "float",
    "bool",
    "timestamp",
    "date",
    "json",
    "any",
]
"""The stable floor: types every validator must map, for every format."""

_ArtifactFieldTypeExtension = Literal[
    "decimal", "binary", "time", "array", "struct", "map"
]

ArtifactFieldTypeExtended: TypeAlias = ArtifactFieldType | _ArtifactFieldTypeExtension
"""Additive extension. Declarations use this, so a member can be declared before
every validator supports it — resolving to ``unsupported`` for a format rather
than widening the floor above."""

# The runtime sets are read off the Literals, so each member is spelled once.
# The contract toolkit's src/SdkNames.pkl copies them; its test-sdk-import.py
# compares that copy with these sets.
ARTIFACT_FIELD_TYPES: Final[frozenset[str]] = frozenset(get_args(ArtifactFieldType))
"""Runtime membership test for :data:`ArtifactFieldType`."""

ARTIFACT_FIELD_TYPES_EXTENDED: Final[frozenset[str]] = ARTIFACT_FIELD_TYPES | frozenset(
    get_args(_ArtifactFieldTypeExtension)
)
"""Runtime membership test for :data:`ArtifactFieldTypeExtended`."""


# ---------------------------------------------------------------------------
# The format vocabulary
# ---------------------------------------------------------------------------
#
# Mirrors the contract toolkit's ``ArtifactFormat`` typealias. This is the
# *content* format, not the file extension: SDK NDJSON artifacts are
# conventionally written with a ``.json`` suffix and are still ``ndjson`` here.
#
# The SDK does not police this vocabulary when loading a declaration. A newer
# toolkit may declare a format this SDK has no validator for, and the honest
# answer to that is ``unsupported`` at dispatch — naming the format that had no
# validator — rather than ``absent``, which would claim the declaration itself was
# unreadable.

FORMAT_NDJSON: Final = "ndjson"
"""Line-delimited JSON. Streamed line by line; stdlib and ``msgspec`` only."""

FORMAT_PARQUET: Final = "parquet"
"""Columnar. Checked by reading the file footer — no row is ever read."""

ArtifactFormat = Literal["ndjson", "parquet"]
"""Physical container format of a declared artifact. Each format has its own
validator with its own dependency floor."""

ARTIFACT_FORMATS: Final[frozenset[str]] = frozenset(get_args(ArtifactFormat))
"""Runtime membership test for :data:`ArtifactFormat`."""


# ---------------------------------------------------------------------------
# The declared-path grammar
# ---------------------------------------------------------------------------


@final
class _ElementStep:
    """The ``[]`` step: descend into an array's element.

    A singleton rather than a string so it can never collide with a member whose
    name is literally ``"[]"`` — legal in JSON, and the walkers compare by identity.
    """

    __slots__ = ()

    def __repr__(self) -> str:
        return "[]"


ELEMENT_STEP: Final = _ElementStep()
"""The one :class:`_ElementStep`. Compare with ``is``."""

FieldPathStep: TypeAlias = str | _ElementStep
"""One step of a parsed path: a member name, or :data:`ELEMENT_STEP`."""


def parse_field_path(path: str) -> tuple[FieldPathStep, ...]:
    """Split a declared path into steps, resolving the two documented step kinds.

    ``.name`` descends into a container's named member and ``[]`` into an array's
    element, so ``attributes.columns[].name`` is
    ``("attributes", "columns", ELEMENT_STEP, "name")``. Each validator resolves the
    element step for its own format — the physical spelling differs (parquet writes
    the same leaf as ``columns.list.element.name`` under the 3-level list encoding
    and ``columns.bag.array.name`` under the legacy 2-level one), which is exactly
    why the declaration says what is *meant* instead.

    **A path this grammar does not cover is returned as plain dotted segments**, so
    it resolves exactly as it did before this function existed. The contract toolkit
    rejects those at generation time (``a[0]`` selects one element rather than
    describing every one; ``[]`` has no container to descend into), and a
    declaration that reached the SDK anyway is a reason to report one field
    unresolved, never to fail the artifact's whole check.
    """
    steps: list[FieldPathStep] = []
    for segment in path.split("."):
        base = segment
        depth = 0
        while base.endswith("[]"):
            base = base[:-2]
            depth += 1
        if (depth and not base) or "[" in base or "]" in base:
            # "[]" with nothing to descend into, or a bracket anywhere but the end —
            # not the grammar. Fall back whole, rather than part-parsed, so the
            # result is one predictable shape.
            return tuple(path.split("."))
        steps.append(base)
        steps.extend(ELEMENT_STEP for _ in range(depth))
    return tuple(steps)


def has_element_step(steps: Sequence[FieldPathStep]) -> bool:
    """Whether ``steps`` addresses many values rather than one.

    Validators keep their single-value fast path for the common case and pay for the
    fan-out walk only on a declaration that asked for it.
    """
    return any(step is ELEMENT_STEP for step in steps)


# ---------------------------------------------------------------------------
# What a schema source resolves to
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DeclaredField:
    """One field an app declares it requires of an artifact.

    Nested payloads are addressed by **path plus a container type**, not by a
    recursive type grammar: ``payload.rows`` typed ``array`` rather than a nested
    schema literal. The deeply-nested case never needs the grammar because it
    delegates to an executable model (see :class:`ModelDeclaration`).
    """

    path: str
    """Field name, or a path for a nested field.

    Two step kinds, parsed by :func:`parse_field_path`: ``.name`` descends into a
    container's named member (``payload.rows``) and ``[]`` into an array's element
    (``tags[]``, ``attributes.columns[].name``). On an element path ``required``
    reads *per element*, so an empty array satisfies it vacuously."""
    type: ArtifactFieldTypeExtended = "any"
    """Declared logical type. ``any`` means "must be present, type not asserted" —
    so a thin declaration can assert presence without anyone inventing a wrong type
    to satisfy the vocabulary."""
    required: bool = True
    """When False the field is type-checked only if present."""
    description: str = ""
    """What the field carries and what the consumer expects of it, carried through
    from the declaration verbatim.

    Never asserted — the contract toolkit requires it at authoring time precisely
    because a bare name/type pair states the assertion but not why it holds, and a
    declaration is read by whoever is debugging the hand-off that just failed.
    Dropping it at the loader would throw that away exactly where it is wanted.
    Defaults to "" so a source that has no such text is not forced to invent one.
    """


@dataclass(frozen=True)
class FieldMapDeclaration:
    """A declaration resolved to an explicit field map — the ``ContractSource`` shape.

    Checked by diffing: declared names and logical types against what the artifact
    actually carries.
    """

    fields: tuple[DeclaredField, ...] = ()
    artifact_format: str = ""
    """Format the app declared this artifact is in — see :data:`ArtifactFormat`.

    Carried on the declaration rather than passed alongside it because the app
    states it explicitly (the contract toolkit gives ``format`` no default) and the
    wrapper dispatches on it. The alternative is a caller inferring the format from
    the path suffix, which is the same path-shape inference that let the earlier
    upload-time hook match nothing and silently validate zero records. "" means no
    format was declared, and dispatch reports ``unsupported`` rather than guessing.
    """

    @property
    def field_count(self) -> int:
        """How many fields the declaration names."""
        return len(self.fields)


@dataclass(frozen=True)
class ModelDeclaration:
    """A declaration resolved to an executable typed model — the ``ModelSource`` shape.

    Nothing is authored: the model *is* the declaration, which is what makes the
    500-type / 4000-property asset case tractable. Checked by delegation to the
    model's own validation, never by diffing — a model carries no column mapping,
    which is why the parquet x model cell is genuinely ``unsupported`` and says so
    rather than guessing.
    """

    model: type
    artifact_format: str = FORMAT_NDJSON
    """Format this model is being delegated to for — see :data:`ArtifactFormat`.

    Unlike a field map, a model carries no format of its own, so the source states
    which hand-off it is standing in for. Defaults to :data:`FORMAT_NDJSON`, the
    only cell that can actually delegate; ``parquet`` is accepted and resolves to
    ``unsupported``, which is the point — the cell says so out loud.
    """

    @property
    def field_count(self) -> int:
        """Always 0: a model declares no enumerable field list at this layer."""
        return 0


ArtifactDeclaration: TypeAlias = FieldMapDeclaration | ModelDeclaration
"""Tagged union of what a :class:`~application_sdk.validation.protocols.SchemaSource`
resolves to. A union rather than one struct with optional halves, so a validator
cannot silently treat "declared no fields" and "delegate to a model" as the same
thing."""


# ---------------------------------------------------------------------------
# The outcome vocabulary
# ---------------------------------------------------------------------------

OUTCOME_CLEAN: Final = "clean"
"""Checked against a declaration; nothing failed."""

OUTCOME_FLAGGED: Final = "flagged"
"""Checked against a declaration; at least one unit failed."""

OUTCOME_NOT_DECLARED: Final = "not_declared"
"""No declaration exists for this artifact. Carries ``boundary``: a finding on an
entrypoint's public interface, informational on an internal ``@task``."""

OUTCOME_UNSUPPORTED: Final = "unsupported"
"""A declaration exists but this (format x source) cell cannot check it — e.g.
parquet x model. Never silence."""

OUTCOME_ABSENT: Final = "absent"
"""The artifact itself was not readable: missing, empty, or a malformed declaration
artifact that degraded to a warning rather than an exception into the caller."""

ArtifactValidationOutcome = Literal[
    "clean", "flagged", "not_declared", "unsupported", "absent"
]
"""Every artifact hand-off emits exactly one of these — the negatives included.
A check that reports nothing is indistinguishable from a check that passed, and
that ambiguity is itself a defect: the earlier upload-time hook returned early and
emitted nothing when its path gate did not match, so an app could look adopted
while validating zero records."""

ARTIFACT_VALIDATION_OUTCOMES: Final[frozenset[str]] = frozenset(
    {
        OUTCOME_CLEAN,
        OUTCOME_FLAGGED,
        OUTCOME_NOT_DECLARED,
        OUTCOME_UNSUPPORTED,
        OUTCOME_ABSENT,
    }
)
"""Runtime membership test for :data:`ArtifactValidationOutcome`."""


# ---------------------------------------------------------------------------
# The posture axes
# ---------------------------------------------------------------------------
#
# Three small vocabularies, and they are deliberately three rather than one. The
# outcome above says what was found; these say what the app's posture *is*, why
# the outcome landed where it did, and what the posture then did about it.
# Collapsing any pair produces the failure the preflight gate already learned to
# avoid: a single "blocked" value that cannot distinguish "the artifact is wrong"
# from "our check fell over".

MODE_HARD: Final = "hard"
"""A negative verdict fails the activity. Always a deliberate per-app opt-in."""

MODE_SOFT: Final = "soft"
"""A negative verdict is reported as ``would_block`` and the hand-off proceeds."""

MODE_OFF: Final = "off"
"""The ``ATLAN_VALIDATE_ARTIFACTS`` kill switch is down — no check runs at all.

Never declared by an app; only ever *resolved*. It exists because the posture
event has to be able to say "this app emitted no outcome rows because nothing
ran", which is a different fact from "this app is soft and nothing was flagged".
"""

ArtifactValidationMode = Literal["hard", "soft", "off"]
"""An app's resolved artifact-validation posture."""

ARTIFACT_VALIDATION_MODES: Final[frozenset[str]] = frozenset(
    {MODE_HARD, MODE_SOFT, MODE_OFF}
)
"""Runtime membership test for :data:`ArtifactValidationMode`."""


CLASSIFICATION_VERDICT: Final = "verdict"
"""A scan ran and returned a real answer about the artifact. Subject to mode."""

CLASSIFICATION_ARTIFACT_UNVERIFIABLE: Final = "artifact_unverifiable"
"""Nothing on the SDK's side broke; there was simply nothing to check, or nothing
to check against — ``not_declared``, ``unsupported``, a missing artifact.

Subject to mode, on the same reasoning the gate applies to
``source_unverifiable``: in hard mode an app has asked for its hand-offs to be
provable, and "we could not prove it" is not a pass."""

CLASSIFICATION_VALIDATOR_BROKEN: Final = "validator_broken"
"""The SDK's own plumbing failed — a plug-in raised, a declaration file could not
be read, the wrapper mis-stepped.

**Always fails open, in either posture.** This is the artifact-side twin of the
gate's ``gate_broken``: a defect in the check may never fail a healthy run, or
the check becomes a new source of outages instead of a guard against them."""

ArtifactClassification = Literal["verdict", "artifact_unverifiable", "validator_broken"]
"""Why an outcome landed where it did — the second axis, orthogonal to the
outcome itself. Two of the three are subject to mode; the third never is."""

ARTIFACT_CLASSIFICATIONS: Final[frozenset[str]] = frozenset(
    {
        CLASSIFICATION_VERDICT,
        CLASSIFICATION_ARTIFACT_UNVERIFIABLE,
        CLASSIFICATION_VALIDATOR_BROKEN,
    }
)
"""Runtime membership test for :data:`ArtifactClassification`."""


ENFORCEMENT_BLOCKED: Final = "blocked"
"""Hard mode, and this outcome failed the activity."""

ENFORCEMENT_WOULD_BLOCK: Final = "would_block"
"""Soft mode, and this outcome *would* have failed the activity in hard mode.

The whole point of the soft posture: it is the loud, queryable record that makes
the false-positive rate measurable before anyone graduates (FND-694)."""

ENFORCEMENT_NONE: Final = ""
"""This outcome was never blockable — a clean scan, a validator that broke, or an
undeclared artifact on an app-internal contract.

Empty rather than absent, and always emitted, so a consumer filters on a value
instead of branching on presence."""

ArtifactEnforcement = Literal["blocked", "would_block", ""]
"""What the posture actually did with this outcome."""

ARTIFACT_ENFORCEMENTS: Final[frozenset[str]] = frozenset(
    {ENFORCEMENT_BLOCKED, ENFORCEMENT_WOULD_BLOCK, ENFORCEMENT_NONE}
)
"""Runtime membership test for :data:`ArtifactEnforcement`."""


def artifact_validation_mode(*, enforce: bool, enabled: bool = True) -> str:
    """Render the resolved posture for an app as its event value.

    One site, so the posture event and every outcome row agree on the spelling.

    Args:
        enforce: Whether the app resolved to hard mode.
        enabled: Whether artifact validation runs at all
            (``ATLAN_VALIDATE_ARTIFACTS``). ``False`` wins over ``enforce``: a
            hard-mode app on a deployment with the switch down blocks nothing,
            and the posture row must say so rather than promising enforcement
            that is not happening.

    Returns:
        :data:`MODE_HARD`, :data:`MODE_SOFT` or :data:`MODE_OFF`.
    """
    if not enabled:
        return MODE_OFF
    return MODE_HARD if enforce else MODE_SOFT


def artifact_enforcement(
    report: ArtifactValidationReport, *, enforce: bool
) -> ArtifactEnforcement:
    """What the app's posture does with one report — the single decision site.

    The caller emits this value and blocks on exactly this value, so
    ``"blocked"`` and ``"would_block"`` are two returns from one expression over
    one input. They cannot come to disagree about which outcomes are blockable,
    and the outcome event cannot carry an attribute set for one that it does not
    carry for the other — which is what makes the soft-mode rows a usable
    forecast of what hard mode would have done.

    Args:
        report: The outcome to judge.
        enforce: Whether the app resolved to hard mode.

    Returns:
        :data:`ENFORCEMENT_BLOCKED`, :data:`ENFORCEMENT_WOULD_BLOCK`, or
        :data:`ENFORCEMENT_NONE` when the outcome was never blockable.
    """
    if not report.enforceable:
        return ENFORCEMENT_NONE
    return ENFORCEMENT_BLOCKED if enforce else ENFORCEMENT_WOULD_BLOCK


ArtifactFailureKind = Literal["missing", "type_mismatch", "undecodable", "invalid"]
"""Why one unit failed. ``missing``/``type_mismatch`` come from a field-map diff,
``undecodable`` from a unit that could not be parsed at all, ``invalid`` from a
model delegating its own validation messages back."""

UNIT_RECORD: Final = "record"
"""Unit for the streaming per-record formats (NDJSON)."""

UNIT_COLUMN: Final = "column"
"""Unit for the metadata-only formats, where the footer schema is diffed and no row
is ever read (parquet)."""


# ---------------------------------------------------------------------------
# The report
# ---------------------------------------------------------------------------

_RETAINED_FAILURES: Final = ARTIFACT_VALIDATION_MAX_ITEMS_PER_AXIS
"""How many failures :meth:`ArtifactValidationReport.add_failure` keeps as samples.

Every later failure is only counted. The scan runs in the worker, so a drift that
fails every record of a multi-million-row hand-off would otherwise hold one
failure object per failing field per record, about 340 bytes each, in the pod
until the activity ends. Both output surfaces list at most
:data:`~application_sdk.constants.ARTIFACT_VALIDATION_MAX_ITEMS_PER_AXIS` rows by
default, so keeping more would retain rows nothing renders."""


@dataclass(frozen=True)
class ArtifactValidationFailure:
    """One failing unit — a record that broke, or a column that disagreed."""

    kind: ArtifactFailureKind
    """Why it failed."""
    field: str = ""
    """Declared field path involved, or "" when the whole unit failed."""
    expected: str = ""
    """Declared logical type ("" when not a type question)."""
    actual: str = ""
    """Observed type ("" when not a type question, or unknown)."""
    file: str = ""
    """Artifact file the unit came from ("" when validated in-memory)."""
    line: int = 0
    """1-based record line within ``file``; 0 for column units and in-memory checks."""
    # ``dataclasses.field`` qualified: this class has a member named ``field``,
    # which shadows a bare ``field`` import inside the class body.
    errors: list[str] = dataclasses.field(default_factory=list)
    """Human-readable messages. A list, mirroring ``AssetValidationFailure.errors``,
    because a delegating model returns several at once."""


@dataclass
class ArtifactValidationReport:
    """Aggregate outcome of validating one artifact against one declaration.

    Mirrors :class:`~application_sdk.validation.assets.AssetValidationReport`:
    scalar counts, a bounded failure list, ``ok``/``failed``, and a
    ``format_report(*, max_items=...)`` renderer that shares its cap with the
    telemetry matrix.

    ``total``/``passed`` count **units**, named by :attr:`unit` — records for a
    streaming scan, columns for a footer diff — so the same four scalars describe
    both without a consumer inferring the unit from the format.

    The three non-scan outcomes have no counts to report and are built through
    :meth:`not_declared`, :meth:`unsupported` and :meth:`absent`, which pin
    :attr:`verdict`. Everything else derives its outcome from the failure list, so
    "reported clean" and "found nothing wrong" cannot come apart.
    """

    artifact_format: str = ""
    """``ndjson`` / ``parquet`` — "" when nothing was read."""
    schema_source: str = ""
    """``contract`` / ``model`` — "" when no declaration was resolved."""
    unit: str = ""
    """What ``total``/``passed`` count: :data:`UNIT_RECORD` or :data:`UNIT_COLUMN`."""
    fields_declared: int = 0
    """How many fields the declaration named (0 for a model declaration)."""
    total: int = 0
    """Units examined. Always the whole artifact — the scan is never sampled."""
    passed: int = 0
    """Units with no failure."""
    failures: list[ArtifactValidationFailure] = dataclasses.field(default_factory=list)
    """Sample failures, in scan order. When recorded through :meth:`add_failure`,
    at most ``_RETAINED_FAILURES``; the rest are counted in
    :attr:`dropped_failures`. Read :attr:`failure_count` or :attr:`failure_counts`
    for totals, never ``len(failures)``.

    Before FND-5657 the built-in validators kept every failure here. They now
    keep a sample, and per-failure detail past it is not retained: a consumer
    that iterated this list for totals must read :attr:`failure_count` or
    :attr:`failure_counts` instead."""
    boundary: bool = False
    """Whether this hand-off sits on an entrypoint's public interface."""
    validator_broken: bool = False
    """The SDK's own plumbing failed, rather than anything being wrong with the
    artifact — a plug-in raised, a declaration file was unreadable, the wrapper
    mis-stepped.

    One boolean rather than a stored classification, so :attr:`classification`
    stays derived and "reported broken" and "actually broke" cannot come apart —
    the same reason :attr:`outcome` derives from :attr:`verdict` and the failure
    list. Set only by the wrapper's own guard rails; a format validator never sets
    it, because a validator reporting on itself is the one report that has to come
    from outside it."""
    reason: str = ""
    """Short explanation, chiefly for the non-scan outcomes."""
    verdict: ArtifactValidationOutcome | None = None
    """Pinned non-scan outcome. ``None`` means "a scan ran; derive it"."""
    dropped_failures: dict[ArtifactFailureKind, int] = dataclasses.field(
        default_factory=dict
    )
    """Failures counted but not kept, by kind. Every count the report gives is the
    samples plus these, so a validator that appends to :attr:`failures` directly
    is still counted correctly.

    Declared last so every earlier field keeps its positional slot."""

    # -- derived ---------------------------------------------------------

    @property
    def outcome(self) -> ArtifactValidationOutcome:
        """The single value the outcome event reports."""
        if self.verdict is not None:
            return self.verdict
        return OUTCOME_CLEAN if self.ok else OUTCOME_FLAGGED

    @property
    def ok(self) -> bool:
        """True when nothing failed.

        The non-scan outcomes are ``ok`` too: they are honest reports that no check
        ran, not verdicts against the artifact.
        """
        return self.failure_count == 0

    @property
    def failure_count(self) -> int:
        """Every failure recorded, kept or not — the problem-row count."""
        return len(self.failures) + sum(self.dropped_failures.values())

    @property
    def failure_counts(self) -> dict[ArtifactFailureKind, int]:
        """Every failure recorded, kept or not, by kind."""
        counts: dict[ArtifactFailureKind, int] = dict(self.dropped_failures)
        for f in self.failures:
            counts[f.kind] = counts.get(f.kind, 0) + 1
        return counts

    def add_failure(self, failure: ArtifactValidationFailure) -> None:
        """Record one failure: kept as a sample while fewer than
        ``_RETAINED_FAILURES`` are held, otherwise only counted.

        Validators record through this rather than appending to :attr:`failures`,
        so the memory a scan holds stays bounded however many units fail.
        """
        if len(self.failures) < _RETAINED_FAILURES:
            self.failures.append(failure)
            return
        kind = failure.kind
        self.dropped_failures[kind] = self.dropped_failures.get(kind, 0) + 1

    @property
    def failed(self) -> int:
        """Units that failed — ``total - passed``, never a row count.

        A record can break on several fields at once, so :attr:`failure_count` is a
        problem-row count and can exceed this.
        """
        return self.total - self.passed

    @property
    def classification(self) -> ArtifactClassification:
        """Which axis this outcome sits on — the posture's second input.

        Derived, never stored: :data:`CLASSIFICATION_VALIDATOR_BROKEN` when the
        SDK's own plumbing failed, :data:`CLASSIFICATION_VERDICT` when a scan
        actually ran, and :data:`CLASSIFICATION_ARTIFACT_UNVERIFIABLE` for the
        non-scan outcomes, where nothing on our side broke and there was simply
        nothing to check or nothing to check against.

        The broken case is tested first on purpose. Every plumbing failure
        degrades to ``absent``, so it shares an outcome with the honest "the
        artifact was not there" — and those two must never share a posture
        answer.
        """
        if self.validator_broken:
            return CLASSIFICATION_VALIDATOR_BROKEN
        if self.verdict is None:
            return CLASSIFICATION_VERDICT
        return CLASSIFICATION_ARTIFACT_UNVERIFIABLE

    @property
    def enforceable(self) -> bool:
        """Whether an app's posture is allowed to block on this outcome.

        Three exclusions, each for its own reason:

        * :data:`CLASSIFICATION_VALIDATOR_BROKEN` — a defect in the SDK's check
          may never fail a healthy run, in either posture. This is the axis the
          gate calls ``gate_broken`` and it always fails open.
        * :data:`OUTCOME_CLEAN` — nothing was wrong.
        * :data:`OUTCOME_NOT_DECLARED` off a public boundary — ADR-0020 makes
          declaration *optional* on app-internal ``@task`` contracts, so blocking
          there would enforce a rule the ADR deliberately did not make. On an
          entrypoint's ``input_type``/``output_type`` it is a finding like any
          other, because that interface is read by another app or by the DAG.

        Everything else is enforceable: ``flagged`` is a verdict against the
        artifact, and ``unsupported``/``absent`` mean the app declared something
        the hand-off could not be proved against.

        Note this is a property of the *report*, not of the posture — soft mode
        evaluates it identically and emits ``would_block``, which is what makes
        the soft rows a forecast rather than a guess.
        """
        if self.classification == CLASSIFICATION_VALIDATOR_BROKEN:
            return False
        outcome = self.outcome
        if outcome == OUTCOME_CLEAN:
            return False
        if outcome == OUTCOME_NOT_DECLARED:
            return self.boundary
        return True

    @property
    def undecodable(self) -> int:
        """Units that could not be parsed at all.

        Derived from the recorded failures rather than tracked alongside them, so
        the two cannot disagree.
        """
        return self.failure_counts.get("undecodable", 0)

    # -- non-scan constructors -------------------------------------------

    @classmethod
    def not_declared(
        cls, *, boundary: bool, reason: str = "no artifact schema declared"
    ) -> ArtifactValidationReport:
        """No declaration exists. A finding on the boundary, informational inside."""
        return cls(verdict=OUTCOME_NOT_DECLARED, boundary=boundary, reason=reason)

    @classmethod
    def unsupported(
        cls,
        *,
        artifact_format: str,
        schema_source: str,
        reason: str,
        boundary: bool = False,
    ) -> ArtifactValidationReport:
        """This (format x source) cell cannot check the declaration it was given."""
        return cls(
            verdict=OUTCOME_UNSUPPORTED,
            artifact_format=artifact_format,
            schema_source=schema_source,
            reason=reason,
            boundary=boundary,
        )

    @classmethod
    def absent(
        cls,
        *,
        reason: str,
        artifact_format: str = "",
        schema_source: str = "",
        boundary: bool = False,
        validator_broken: bool = False,
    ) -> ArtifactValidationReport:
        """The artifact or its declaration could not be read at all.

        ``validator_broken`` splits the one outcome across both classifications:
        default ``False`` for the honest "the artifact was not there", ``True``
        when it was the SDK's own plumbing that failed. The outcome is the same
        because there is nothing else it could be; the posture answer is not.
        """
        return cls(
            verdict=OUTCOME_ABSENT,
            artifact_format=artifact_format,
            schema_source=schema_source,
            reason=reason,
            boundary=boundary,
            validator_broken=validator_broken,
        )

    # -- rendering -------------------------------------------------------

    def format_report(
        self, *, max_items: int = ARTIFACT_VALIDATION_MAX_ITEMS_PER_AXIS
    ) -> str:
        """Render a human-readable summary.

        ``max_items`` caps how many failures are *listed*, never how many are
        examined — the headline counts always reflect the whole artifact. Defaults
        to :data:`~application_sdk.constants.ARTIFACT_VALIDATION_MAX_ITEMS_PER_AXIS`,
        the same cap :func:`artifact_validation_matrix_json` applies to the
        structured telemetry, so the two surfaces stay in lockstep.
        """
        if self.verdict is not None:
            head = f"Artifact validation: {self.outcome}"
            if self.verdict == OUTCOME_NOT_DECLARED:
                head += " (boundary)" if self.boundary else " (internal)"
            return f"{head} — {self.reason}" if self.reason else head

        cell = f"{self.artifact_format or '?'} x {self.schema_source or '?'}"
        unit = self.unit or "unit"
        lines = [
            f"Artifact validation [{cell}]: {self.outcome} — "
            f"{self.passed}/{self.total} {unit}s passed, {self.failed} failed, "
            f"{self.undecodable} undecodable, {self.fields_declared} field(s) declared"
        ]
        shown = self.failures[:max_items]
        lines.extend(f"  {_failure_line(f)}" for f in shown)
        # Split the overflow by kind so a tail of undecodable records is never
        # miscounted as type mismatches — matching the disjoint headline. Counted
        # from the totals, not the samples, so failures that were only counted
        # still land in the overflow line.
        remaining = self.failure_counts
        for f in shown:
            remaining[f.kind] -= 1
        for kind in sorted(remaining):
            if remaining[kind]:
                lines.append(f"  ... and {remaining[kind]} more {kind}")
        return "\n".join(lines)


def _failure_line(failure: ArtifactValidationFailure) -> str:
    """Render one failure row for :meth:`ArtifactValidationReport.format_report`."""
    label = failure.field or "<record>"
    loc = _location(failure.file, failure.line)
    detail = "; ".join(failure.errors)
    if failure.expected or failure.actual:
        types = f" (declared {failure.expected or '?'}, found {failure.actual or '?'})"
    else:
        types = ""
    suffix = f": {detail}" if detail else ""
    return f"{failure.kind.upper()} {label}{types}{loc}{suffix}"


def _location(file: str, line: int) -> str:
    if file and line:
        return f" ({file}:{line})"
    if file:
        return f" ({file})"
    return ""


# ---------------------------------------------------------------------------
# Telemetry
# ---------------------------------------------------------------------------

_MATRIX_ERROR_MAXLEN: Final = 300
"""Per-row message cap (chars). A delegating model's messages can be long, so
truncate: a single row must not be able to bloat the ClickHouse attribute."""


def artifact_validation_matrix_json(
    report: ArtifactValidationReport,
    *,
    max_items: int = ARTIFACT_VALIDATION_MAX_ITEMS_PER_AXIS,
) -> str:
    """Compact per-failure drill-down for the outcome event, as one JSON string.

    Lands as a single ``LogAttributes`` value in ClickHouse so a consumer can
    ``JSONExtract`` the per-failure detail against workflow outcomes with no schema
    change (mirrors the preflight gate's ``check_matrix`` and the asset validator's
    ``asset_validation_matrix``). Small fixed fields only, bounded to ``max_items``
    rows by the same constant :meth:`ArtifactValidationReport.format_report` uses,
    so the human report and the telemetry can never drift.

    **Always returns a value — ``"[]"`` when there is nothing to show** — so
    consumers parse it unconditionally instead of branching on presence. A branch
    mishandled in the dropping direction is how a hand-off that never reached a
    verdict vanishes from the numerator it belongs in.
    """
    rows = [
        {
            "kind": f.kind,
            "field": f.field,
            "expected": f.expected,
            "actual": f.actual,
            "error": ("; ".join(f.errors))[:_MATRIX_ERROR_MAXLEN],
            "file": f.file,
            "line": f.line,
        }
        for f in report.failures[:max_items]
    ]
    return msgspec.json.encode(rows).decode()


def artifact_validation_event_fields(
    report: ArtifactValidationReport,
    *,
    artifact_field: str = "",
    side: str = "",
    mode: str = "",
    enforcement: str = "",
    max_items: int = ARTIFACT_VALIDATION_MAX_ITEMS_PER_AXIS,
) -> dict[str, str | int | bool]:
    """Build the outcome event's attribute map from a report.

    The single mapping site from report to telemetry, so the emitter cannot drift
    from the allowlist. Every key returned here is in
    ``logger_adaptor._KNOWN_EXTRA_KEYS``; anything absent from that allowlist is
    dropped by ``_build_extra_dict`` and silently never reaches OTLP, which is why
    ``tests/unit/validation/test_artifact_event_fields.py`` asserts this map against
    the allowlist rather than against an emit call.

    Every field is present on **every** outcome, negatives included — the matrix as
    ``"[]"``. Emit with::

        logger.info(
            ARTIFACT_VALIDATION_EVENT,
            app_name=...,
            entrypoint=...,
            **artifact_validation_event_fields(report, artifact_field=...),
        )

    Args:
        report: The report to project.
        artifact_field: Output-contract field name the artifact came from.
            Declarations are keyed by ``(entrypoint, field)``, so this plus the
            already-allowlisted ``entrypoint`` identifies the declaration exactly.
            Nothing is inferred from path shape — path-shape inference is precisely
            what made the earlier upload-time hook silently validate nothing.
        side: Which enforcement point emitted this row —
            :data:`~application_sdk.validation.interceptor.ARTIFACT_SIDE_INGEST`
            or
            :data:`~application_sdk.validation.interceptor.ARTIFACT_SIDE_HANDOFF`.
            "" for a caller outside the interceptor, which is the honest answer
            rather than picking a side on its behalf. Always emitted, so a
            consumer never branches on its presence.
        mode: The app's resolved posture, from :func:`artifact_validation_mode`.
            "" for a caller with no posture of its own — the same honest answer
            ``side`` gives, rather than defaulting to ``"soft"`` and reporting a
            posture nobody declared.
        enforcement: What that posture did with this report, from
            :func:`artifact_enforcement`. Passed in rather than recomputed here
            because the caller both *emits* and *acts on* it, and one value
            reaching both is the whole point — a second derivation here could
            emit ``would_block`` on a row the caller blocked.
        max_items: Row cap for the matrix; shared with ``format_report``.

    Returns:
        Keyword arguments for the ``ARTIFACT_VALIDATION_EVENT`` log call.
    """
    return {
        "outcome": report.outcome,
        "reason": report.reason,
        ARTIFACT_FORMAT_KEY: report.artifact_format,
        ARTIFACT_SCHEMA_SOURCE_KEY: report.schema_source,
        ARTIFACT_FIELD_KEY: artifact_field,
        ARTIFACT_SIDE_KEY: side,
        ARTIFACT_UNIT_KEY: report.unit,
        ARTIFACT_TOTAL_KEY: report.total,
        ARTIFACT_PASSED_KEY: report.passed,
        ARTIFACT_FAILED_KEY: report.failed,
        ARTIFACT_UNDECODABLE_KEY: report.undecodable,
        ARTIFACT_FIELDS_DECLARED_KEY: report.fields_declared,
        ARTIFACT_BOUNDARY_KEY: report.boundary,
        ARTIFACT_CLASSIFICATION_KEY: report.classification,
        ARTIFACT_MODE_KEY: mode,
        ARTIFACT_ENFORCEMENT_KEY: enforcement,
        ARTIFACT_VALIDATION_MATRIX_KEY: artifact_validation_matrix_json(
            report, max_items=max_items
        ),
    }
