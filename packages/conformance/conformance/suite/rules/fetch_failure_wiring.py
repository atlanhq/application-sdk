"""Fetch-failure wiring rule definition (P076).

``record_fetch_failure`` with a ``scope`` protects cached assets only when the generated
manifest passes the run's file and count to the publish node.

Rule-id stability (non-migration policy)
----------------------------------------
Rule ids are a permanent public contract.  An id **never migrates and never changes**.
"""

from __future__ import annotations

from conformance.suite.schema.catalog import (
    RemediationKind,
    RemediationReference,
    RuleDefinition,
)
from conformance.suite.schema.disposition import EnforcementTier, FixLocus, RuleScope

RULES: tuple[RuleDefinition, ...] = (
    RuleDefinition(
        id="P076",
        canonical_reference=(
            "application_sdk/contracts/base.py — `PublishInputMixin` declares the "
            "`fetch_failures_path` and `fetch_failure_count` outputs. The publish node "
            "takes them as `$.extract.outputs.fetch_failures_path` and "
            "`$.extract.outputs.fetch_failure_count`."
        ),
        rule_interactions=(
            "E024 asks for a scoped record_fetch_failure. P076 checks that the record "
            "reaches Publish."
        ),
        fix_locus=FixLocus.CONTRACT,
        scope=RuleScope.APP,
        name="FetchFailuresNotWired",
        tier=EnforcementTier.WARN,
        category="publish-handoff",
        autofixable=False,
        orthogonal_gate="tests",
        since="0.70.0",
        rationale=(
            "A scoped record_fetch_failure tells Publish which part of the source could "
            "not be read. Publish sees it only through two args of its manifest node. "
            "Without them the call has no effect on deletes, and nothing reports that. "
            "Customer impact: assets the source could not return for one run are deleted "
            "from the catalog, although the app recorded the failure."
        ),
        short_description=(
            "The app records scoped fetch failures, but no publish node receives "
            "fetch_failures_path and fetch_failure_count"
        ),
        full_description=(
            "Fires once per app, at the first ``record_fetch_failure`` call that passes a\n"
            "``scope``, when the manifests under ``app/generated/`` have at least one\n"
            "publish node and none of them passes both ``fetch_failures_path`` and\n"
            "``fetch_failure_count`` in ``inputs.args``, each read from that output of a node\n"
            "in the same manifest (``$.<node>.outputs.<arg>``).\n"
            "\n"
            "An unscoped record is not flagged: it protects no asset. One wired publish\n"
            "node clears the app, so a second publish node or entrypoint left unwired is\n"
            "not reported.\n"
            "\n"
            "Fix: in the contract, map both args of the publish node that publishes these\n"
            "assets to the outputs of the extract node, then regenerate. The extract\n"
            "output class must inherit ``PublishInputMixin``, which declares both fields.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.GUIDE,
            target="programs/areas/prescriptions.prose.md",
        ),
    ),
)
