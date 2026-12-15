"""The ADR-0026 derivation table, as the P074 check needs it.

``app`` is the marketplace name (``contract/app.pkl``'s ``name``, else ``atlan.yaml``'s). Every other name an
app writes is derived from it, and this module holds the formulas P074 compares
against. FND-6319 moves the derivation into one SDK module. Until that module
exists, the rule carries the table itself (ADR-0026 rule 7), so the formulas here
must change in step with ``docs/adr/0026-app-names-derive-from-the-marketplace-name.md``.

Only the names a repo commits are checked here: the registered App name, the
workflow type, the step name and the task queue. The configmap, object-store
prefixes, namespace, Service, repo, image and Argo package are derived by the
SDK, the toolkit or the platform and never written in an app's own files.
"""

from __future__ import annotations

import re

#: ADR-0026 rule 1: plain lowercase-hyphenated.
APP_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

#: ADR-0026 rule 5: the seven system workflow types that keep their declared name.
#: They are the only fixed exemptions from the workflow-type formula.
SYSTEM_WORKFLOW_TYPES: frozenset[str] = frozenset(
    {
        "PublishWorkflow",
        "QueryIntelligenceWorkflow",
        "LineageWorkflow",
        "KeifuWorkflow",
        "NotificationWorkflow",
        "PowerQueryParserApp",
        "PopularityWorkflow",
    }
)

# The system app that owns each exempt workflow type. The exemption covers the
# type where its owner declares it: publish's App may register
# ``PublishWorkflow``, but no other app may.
SYSTEM_WORKFLOW_OWNERS: dict[str, str] = {
    "PublishWorkflow": "publish",
    "QueryIntelligenceWorkflow": "query-intelligence",
    "KeifuWorkflow": "query-intelligence",
    "LineageWorkflow": "lineage",
    "NotificationWorkflow": "notification-app",
    "PowerQueryParserApp": "powerquery-parser",
    "PopularityWorkflow": "popularity",
}
assert set(SYSTEM_WORKFLOW_OWNERS) == SYSTEM_WORKFLOW_TYPES

#: The system apps that run nodes inside other apps' DAGs. A node on one of their
#: queues (``atlan-<app>-…``) belongs to that app, not to the app whose manifest
#: holds it, so its names are that app's to choose. ``powerquery-parser`` is the
#: Power Query parser's queue spelling; its step name is ``power-query-parser``.
#: ``bridge`` runs a ``bridge:bridge`` node in each partner app's DAG (``altr``,
#: ``bigid``); those partner apps are apps of their own (ADR-0026 rule 5).
SYSTEM_APP_QUEUES: frozenset[str] = frozenset(
    {
        "publish",
        "query-intelligence",
        "lineage",
        "popularity",
        "notification-app",
        "powerquery-parser",
        "bridge",
    }
)

#: The step name Automation Engine stamps on its own nodes (branches, loops).
AUTOMATION_ENGINE = "automation-engine"

_SYSTEM_QUEUE_RE = re.compile(
    r"^atlan-(?P<app>"
    + "|".join(sorted(map(re.escape, SYSTEM_APP_QUEUES), key=len, reverse=True))
    + r")-.+$"
)

_ENTRYPOINT_SEGMENT_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def marketplace_name_problem(app: str) -> str | None:
    """Why *app* is not a valid marketplace name, or ``None`` when it is."""
    if not app:
        return "it is empty"
    if not APP_NAME_RE.match(app):
        return "it is not plain lowercase-hyphenated ([a-z0-9]+(-[a-z0-9]+)*)"
    if app.startswith("atlan-"):
        return "it starts with 'atlan-'"
    if app.endswith("-app"):
        return "it ends with '-app'"
    return None


def canonical_app_name(app: str) -> str:
    """Best-effort canonical spelling of a non-conforming marketplace name.

    Used only to make a finding's message concrete. The owner still decides the
    final name, because renaming the marketplace name is a switch-over (ADR-0026
    rule 6).
    """
    name = re.sub(r"[^a-z0-9]+", "-", app.lower()).strip("-")
    if name.startswith("atlan-"):
        name = name[len("atlan-") :]
    if name.endswith("-app"):
        name = name[: -len("-app")]
    return name or app.lower()


def system_queue_owner(task_queue: str | None) -> str | None:
    """The system app whose queue *task_queue* is, if it is one."""
    if not task_queue:
        return None
    match = _SYSTEM_QUEUE_RE.match(task_queue)
    return match.group("app") if match else None


def workflow_type_ok(app: str, workflow_type: str) -> bool:
    """True when *workflow_type* is ``{app}``, ``{app}:{entrypoint}`` or exempt."""
    if workflow_type in SYSTEM_WORKFLOW_TYPES:
        return True
    if workflow_type == app:
        return True
    prefix, sep, entrypoint = workflow_type.partition(":")
    return (
        bool(sep) and prefix == app and bool(_ENTRYPOINT_SEGMENT_RE.match(entrypoint))
    )


def canonical_workflow_type(app: str, workflow_type: str) -> str:
    """The derived workflow type for a node whose type is *workflow_type*."""
    _, sep, entrypoint = workflow_type.partition(":")
    if sep and _ENTRYPOINT_SEGMENT_RE.match(entrypoint):
        return f"{app}:{entrypoint}"
    return app


def step_name(app: str, tile: str | None) -> str:
    """ADR-0026 step name: ``{app}`` for a one-tile app, ``{app}-{tile}`` otherwise.

    A tile named after the app does not repeat it: tile ``anomalo`` of app
    ``anomalo`` is step ``anomalo``, never ``anomalo-anomalo``.
    """
    return app if tile is None or tile == app else f"{app}-{tile}"


def task_queue_ok(app: str, task_queue: str) -> bool:
    """True when *task_queue* is ``atlan-{app}-{deployment}`` (or bare ``{app}``).

    The deployment segment is not interpreted: manifests carry the
    ``{deployment_name}`` token, and a deployed queue carries the real name.
    """
    prefix = f"atlan-{app}-"
    return task_queue == app or (
        task_queue.startswith(prefix) and len(task_queue) > len(prefix)
    )


def canonical_task_queue(app: str) -> str:
    """The derived task queue as a generated manifest spells it."""
    return f"atlan-{app}-{{deployment_name}}"
