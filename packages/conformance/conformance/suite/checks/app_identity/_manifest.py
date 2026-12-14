"""P074 over the generated manifests: workflow types, step names, task queues.

Each DAG node in a committed generated ``manifest.json`` is either the app's own
or another app's:

* **Another app's node** runs on a system app's queue (``atlan-publish-…``,
  ``atlan-query-intelligence-…``), runs a toolkit-owned workflow, or is an
  Automation Engine node (``app_name: automation-engine`` with no workflow
  type). Its names belong to that app. The one thing checked is the old K013
  rule: its step name must be the app that runs it, or its logs are written under
  one name and read back under another.
* **The app's own node** must carry the derived names: workflow type ``{app}``
  or ``{app}:{entrypoint}`` (or one of the six system exemptions), step name
  ``{app}`` (one-tile app) or ``{app}-{tile}`` (multi-tile app, where the tile is
  the manifest's ``app/generated/<tile>/`` directory and an app with only one
  such directory is a one-tile app), and task queue
  ``atlan-{app}-{deployment}``.

Findings anchor on the contract (see :mod:`._anchor`): the manifest is a
``pkl eval`` output, so the fix and any suppression go in ``contract/app.pkl``.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from conformance.suite.schema.findings import Finding

from ._anchor import ContractAnchor
from ._derivation import (
    AUTOMATION_ENGINE,
    canonical_task_queue,
    canonical_workflow_type,
    step_name,
    system_queue_owner,
    task_queue_ok,
    workflow_type_ok,
)
from ._rule import ADR, SUPPRESSION_POLICY

# Workflow types the contract toolkit owns, mapped to the app that runs them
# (carried over from K013). Automation Engine hosts none of them, so pairing one
# with the AE default step name is drift by construction.
_TOOLKIT_WORKFLOW_APPS: dict[str, str] = {
    "QueryIntelligenceWorkflow": "query-intelligence",
    "PublishWorkflow": "publish",
    "LineageWorkflow": "lineage",
    "PopularityWorkflow": "popularity",
    "NotificationWorkflow": "notification-app",
}

# The built-in node class that sets a toolkit-owned node's names together.
_TOOLKIT_NODE_CLASSES: dict[str, str] = {
    "QueryIntelligenceWorkflow": "QueryIntelligenceNode",
    "PublishWorkflow": "PublishNode",
    "LineageWorkflow": "LineageNode",
    "PopularityWorkflow": "PopularityNode",
    "NotificationWorkflow": "NotificationNode",
}

# A system app's step name, where its queue spells the app differently.
_QUEUE_STEP_NAMES: dict[str, str] = {"powerquery-parser": "power-query-parser"}

_GENERATED_ROOTS = ("app/generated", "contract/generated")


@dataclass(frozen=True)
class _Node:
    manifest: str
    tile: str | None
    node_id: str
    workflow_type: str | None
    task_queue: str | None
    step_names: tuple[str, ...]


def _manifests(root: Path) -> list[tuple[str, str | None, Path]]:
    """``(rel, tile, path)`` for each committed manifest, in both trees.

    ``app/generated/`` is the canonical tree, but a ``contract/generated/``
    manifest committed beside it is still a committed name: an app that moved
    trees can leave the old one behind with the old names. Each tree has its own
    tiles, and a finding's discriminator names the manifest, so the two never
    collide.
    """
    out: list[tuple[str, str | None, Path]] = []
    for rel_root in _GENERATED_ROOTS:
        base = root / rel_root
        if not base.is_dir():
            continue
        found: list[tuple[str, str | None, Path]] = []
        for path in sorted(base.rglob("manifest.json")):
            if not path.is_file():
                continue
            parts = path.relative_to(base).parts
            tile = parts[0] if len(parts) == 2 else None
            if len(parts) > 2:
                continue
            found.append((path.relative_to(root).as_posix(), tile, path))
        out.extend(_one_tile_has_no_tile(found))
    return out


def _one_tile_has_no_tile(
    found: list[tuple[str, str | None, Path]],
) -> list[tuple[str, str | None, Path]]:
    """Drop the tile from a bundle that generates only one.

    A one-tile app's step name is ``{app}`` whichever layout its contract uses:
    ``app/generated/ssrs/manifest.json`` alone is a one-tile app, not tile
    ``ssrs`` of a bundle (ADR-0026 rule 2).
    """
    tiles = {tile for _, tile, _ in found if tile is not None}
    if len(tiles) > 1:
        return found
    return [(rel, None, path) for rel, _, path in found]


def _str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _step(value: Any) -> str | None:
    """A step-name position's value. An empty string is a (wrong) name, kept so
    it is reported; only a missing or non-string position is absent."""
    return value if isinstance(value, str) else None


def _nodes(rel: str, tile: str | None, data: Any) -> Iterator[_Node]:
    dag = data.get("dag") if isinstance(data, dict) else None
    if not isinstance(dag, dict):
        return
    for node_id, node in dag.items():
        if not isinstance(node, dict):
            continue
        raw_inputs = node.get("inputs")
        inputs: dict[str, Any] = raw_inputs if isinstance(raw_inputs, dict) else {}
        raw_args = inputs.get("args")
        args: dict[str, Any] = raw_args if isinstance(raw_args, dict) else {}
        names = tuple(
            dict.fromkeys(
                n
                for n in (
                    _step(node.get("app_name")),
                    _step(inputs.get("app_name")),
                    _step(args.get("app_name")),
                )
                if n is not None
            )
        )
        yield _Node(
            manifest=rel,
            tile=tile,
            node_id=str(node_id),
            workflow_type=_str(inputs.get("workflow_type")),
            task_queue=_str(inputs.get("task_queue")),
            step_names=names,
        )


def _foreign_finding(
    app: str, node: _Node, anchor: ContractAnchor
) -> tuple[bool, Finding | None]:
    """Whether *node* is another app's, and the K013 finding if it is misattributed."""
    owner = system_queue_owner(node.task_queue)
    if owner is not None and owner != app:
        expected = _QUEUE_STEP_NAMES.get(owner, owner)
        wrong = [n for n in node.step_names if n != expected]
        if not wrong:
            return True, None
        evidence = f"dispatches to '{node.task_queue}'"
        return True, _misattributed(node, expected, wrong[0], evidence, anchor)

    toolkit_app = _TOOLKIT_WORKFLOW_APPS.get(node.workflow_type or "")
    if toolkit_app is not None and toolkit_app != app:
        if AUTOMATION_ENGINE in node.step_names:
            evidence = f"runs '{node.workflow_type}'"
            return True, _misattributed(
                node, toolkit_app, AUTOMATION_ENGINE, evidence, anchor
            )
        return True, None

    if node.step_names == (AUTOMATION_ENGINE,) and not (
        node.task_queue is not None and task_queue_ok(app, node.task_queue)
    ):
        # Hosted by Automation Engine: a branch, a loop, or an AE workflow. A node
        # on the app's own queue is the app's, whatever its step name says.
        return True, None
    return False, None


def _misattributed(
    node: _Node, expected: str, declared: str, evidence: str, anchor: ContractAnchor
) -> Finding:
    node_class = _TOOLKIT_NODE_CLASSES.get(node.workflow_type or "")
    remedy = (
        f"replace the hand-written DAGNode with the built-in '{node_class}', which "
        f'sets appName and taskQueue together, or set appName = "{expected}"'
        if node_class is not None
        else f'set appName = "{expected}" on the node'
    )
    return anchor.finding(
        discriminator=f"{node.manifest}:{node.node_id}:step-name",
        message=(
            f"DAG node '{node.node_id}' in '{node.manifest}' {evidence}, so "
            f"'{expected}' runs it, but its app_name is '{declared}'. app_name is "
            f"the step name its logs are written under and read back by, so the run "
            f"page shows 'No error logs available' for this step (folded in from "
            f"K013). In '{anchor.file}', {remedy}, then regenerate with "
            f"'pkl eval -m . contract/app.pkl'. Change appName only: taskQueue is "
            f"the routing decision. See {ADR}. {SUPPRESSION_POLICY} Suppress with "
            f"'{anchor.directive}' above line {anchor.line} of '{anchor.file}'."
        ),
    )


def _own_findings(app: str, node: _Node, anchor: ContractAnchor) -> list[Finding]:
    findings: list[Finding] = []
    where = f"DAG node '{node.node_id}' in '{node.manifest}'"
    tail = (
        f"Fix it in '{anchor.file}' and regenerate with 'pkl eval -m . "
        f"contract/app.pkl'. An existing app renames in one pinned switch-over "
        f"release (ADR-0026 rule 6). See {ADR}. {SUPPRESSION_POLICY} Suppress with "
        f"'{anchor.directive}' above line {anchor.line} of '{anchor.file}'."
    )

    if node.workflow_type is not None and not workflow_type_ok(app, node.workflow_type):
        canonical = canonical_workflow_type(app, node.workflow_type)
        findings.append(
            anchor.finding(
                discriminator=f"{node.manifest}:{node.node_id}:workflow-type",
                message=(
                    f"{where} has workflow type '{node.workflow_type}', but the "
                    f"workflow type is derived from the marketplace name '{app}': "
                    f"'{app}' or '{app}:{{entrypoint}}' (here '{canonical}'). Only "
                    f"the six system workflow types are exempt. {tail}"
                ),
            )
        )

    expected = step_name(app, node.tile)
    wrong = [n for n in node.step_names if n != expected]
    if wrong:
        if node.tile is None:
            shape = "'{app}' in a one-tile app"
        elif node.tile == app:
            shape = f"'{{app}}' for tile '{node.tile}', which is the app's own name"
        else:
            shape = f"'{{app}}-{{tile}}' with tile '{node.tile}'"
        findings.append(
            anchor.finding(
                discriminator=f"{node.manifest}:{node.node_id}:step-name",
                message=(
                    f"{where} has step name (app_name) "
                    f"{', '.join(repr(n) for n in wrong)}, but the step name is "
                    f"derived: {shape}, so '{expected}'. The run page reads a "
                    f"step's logs by this name. {tail}"
                ),
            )
        )

    if node.task_queue is not None and not task_queue_ok(app, node.task_queue):
        findings.append(
            anchor.finding(
                discriminator=f"{node.manifest}:{node.node_id}:task-queue",
                message=(
                    f"{where} has task queue '{node.task_queue}', but the task "
                    f"queue is derived: 'atlan-{{app}}-{{deployment}}', so "
                    f"'{canonical_task_queue(app)}'. {tail}"
                ),
            )
        )
    return findings


def check_manifests(root: Path, app: str, anchor: ContractAnchor) -> list[Finding]:
    """P074 findings for every node of every committed generated manifest."""
    findings: list[Finding] = []
    for rel, tile, path in _manifests(root):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        for node in _nodes(rel, tile, data):
            foreign, finding = _foreign_finding(app, node, anchor)
            if foreign:
                if finding is not None:
                    findings.append(finding)
                continue
            findings.extend(_own_findings(app, node, anchor))
    return findings
