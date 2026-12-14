"""Lineage-capability-sheet rule definitions (P074, P075, P076) -- EXPERIMENTAL.

A connector that emits lineage keeps ``lineage-capabilities.yaml`` at its repo root: the raw
material it reads, the asset types it links, the other systems it links to, and the
switches that gate it, each fact tagged ``by: script|ai`` with a ``cite``.  Schema:
``lineage-capability-lab/SCHEMA.md``.

* ``P074`` LineageCapabilitySheetMissing -- WARN: the trigger is a heuristic.
* ``P075`` LineageCapabilitySheetInvalid -- BLOCK: the sheet fails schema v0.
* ``P076`` LineageCapabilitySheetStale -- BLOCK: ``source_hash`` no longer matches the
  files in ``watched_paths``.
"""

from __future__ import annotations

from conformance.suite.schema.catalog import (
    RemediationKind,
    RemediationReference,
    RuleDefinition,
)
from conformance.suite.schema.disposition import EnforcementTier, RuleScope

_GUIDE = RemediationReference(
    kind=RemediationKind.GUIDE, target="programs/areas/prescriptions.prose.md"
)

RULES: tuple[RuleDefinition, ...] = (
    RuleDefinition(
        id="P074",
        canonical_reference=(
            "atlan-metabase-app lineage-capabilities.yaml -- the sheet at the repo root "
            "(pilot reference: to be added with the first app's sheet)."
        ),
        scope=RuleScope.APP,
        name="LineageCapabilitySheetMissing",
        tier=EnforcementTier.WARN,
        category="lineage-capability",
        autofixable=False,
        orthogonal_gate="skip",
        since="0.66.0",
        rationale=(
            "The sheet is the one place that says what an app's lineage can and cannot "
            "link. Without it, answering 'will this source link to that one' means "
            "reading the app's code. "
            "Customer impact: support and solutions cannot tell a customer whether missing "
            "lineage is a gap in the app or a misconfiguration."
        ),
        short_description="App emits lineage but has no lineage-capabilities.yaml",
        full_description=(
            "The repo builds lineage entities but has no ``lineage-capabilities.yaml`` at\n"
            "its root.  Fires when the Python source (tests and infra dirs excluded) calls\n"
            "``Process`` / ``ColumnProcess`` / ``BIProcess`` (``Process(...)``,\n"
            "``Process.creator(...)``), sets ``typeName`` / ``type_name`` to one of them in a\n"
            "dict or keyword, or sets ``arsIdentity`` / ``ars_identity`` (dict key, keyword\n"
            "argument, or store target); or when an ``app/generated/**/manifest.json`` DAG\n"
            "names a miner or lineage workflow.  Importing, comparing or reading these fires\n"
            "nothing.\n"
            "\n"
            "``WARN``: the signal is a heuristic, so an app can fire without emitting\n"
            "lineage.  Not suppressible inline (there is no line to carry a directive).\n"
        ),
        remediation_reference=_GUIDE,
    ),
    RuleDefinition(
        id="P075",
        canonical_reference=(
            "atlan-mysql-app lineage-capabilities.yaml -- a sheet that passes schema v0 "
            "(pilot reference: to be added with the first app's sheet)."
        ),
        scope=RuleScope.APP,
        name="LineageCapabilitySheetInvalid",
        tier=EnforcementTier.BLOCK,
        category="lineage-capability",
        autofixable=False,
        orthogonal_gate="skip",
        since="0.66.0",
        rationale=(
            "A sheet that does not parse, or whose facts lack provenance, cannot be trusted "
            "or joined with other apps' sheets. "
            "Customer impact: a malformed sheet gives support a wrong or empty answer about "
            "which systems an app links."
        ),
        short_description="lineage-capabilities.yaml fails schema lineage-capabilities/v0",
        full_description=(
            "``lineage-capabilities.yaml`` exists but fails schema v0.  One finding per\n"
            "problem: not valid YAML; a missing required key (``schema``, ``app``, ``commit``,\n"
            "``watched_paths``, ``raw_material``, ``points_to``); ``schema`` not\n"
            "``lineage-capabilities/v0``; ``watched_paths`` empty or matching no files; or a\n"
            "leaf fact (each ``raw_material`` item and its ``needs``, ``within_system``,\n"
            "``points_to`` entries, ``switches``, ``catalogued_not_in_lineage``) without\n"
            "``by`` in ``{script, ai}`` or without a ``cite``.\n"
            "\n"
            "``BLOCK``: a sheet that exists is deliberate.\n"
        ),
        remediation_reference=_GUIDE,
    ),
    RuleDefinition(
        id="P076",
        canonical_reference=(
            "atlan-openapi-app lineage-capabilities.yaml -- a sheet whose source_hash "
            "matches its watched_paths (pilot reference: to be added with the first "
            "app's sheet)."
        ),
        scope=RuleScope.APP,
        name="LineageCapabilitySheetStale",
        tier=EnforcementTier.BLOCK,
        category="lineage-capability",
        autofixable=False,
        orthogonal_gate="skip",
        since="0.66.0",
        rationale=(
            "The sheet describes the code at the commit it was generated from. A change to "
            "a watched file without regenerating leaves it describing lineage the app no "
            "longer emits. "
            "Customer impact: support is told the app links a system it stopped linking, or "
            "not told about one it started to."
        ),
        short_description="lineage-capabilities.yaml source_hash differs from its watched_paths",
        full_description=(
            "``source_hash`` in the sheet differs from the sha256 recomputed over the files\n"
            "matching ``watched_paths``.  Hash: files sorted by root-relative posix path;\n"
            "for each, the digest takes the path (utf-8), a NUL byte, the raw file bytes,\n"
            "a NUL byte.  The sheet itself, ``.git``, virtualenvs, ``__pycache__`` and\n"
            "``node_modules`` are never hashed.  Globs: ``**`` spans directories, ``*`` stays\n"
            "in one segment, ``dir/**`` means everything beneath.  A ``sha256:`` prefix on\n"
            "the recorded value is accepted.  A sheet with no ``source_hash`` is also stale.\n"
            "\n"
            "Regenerate the sheet with the app's extractor; do not hand-edit the hash.\n"
            "Do not list generated files in ``watched_paths`` unless regenerating them\n"
            "should also regenerate the sheet.\n"
            "\n"
            "``BLOCK``: a lineage-relevant change must carry its sheet update.\n"
        ),
        remediation_reference=_GUIDE,
    ),
)
