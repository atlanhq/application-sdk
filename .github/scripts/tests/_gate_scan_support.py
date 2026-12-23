"""Fixtures shared by the gate_enforcement_scan test modules.

``test_gate_enforcement_scan.py`` outgrew the test-module size limit
(``test_module_size.py``), so tests for a new area of the arrival scan go in a
module of their own and share these builders with it.
"""

from __future__ import annotations

import json
from collections.abc import Callable

from gate_enforcement_scan import DEFAULT_REQUIRED_CONTEXT

REPO = "atlanhq/atlan-example-app"
GATE = DEFAULT_REQUIRED_CONTEXT
# A head commit date after the fixture repo's last tests.yaml change.
AFTER = "2026-09-04T05:26:42Z"


def _arrival_nodes(*pr_nodes: object) -> str:
    return json.dumps(
        {"data": {"repository": {"pullRequests": {"nodes": list(pr_nodes)}}}}
    )


def _paged_arrival(*pr_nodes: object) -> Callable[[list[str]], str]:
    """A stub that honours `first`, like the server does.

    Without this the fixture hands back every pull request it was given
    whatever page size was asked for, and the over-fetch becomes untestable:
    every exclusion looks free because the pool was never bounded.
    """

    def run(args: list[str]) -> str:
        first = next(
            int(a.split("=", 1)[1]) for a in args if str(a).startswith("first=")
        )
        return _arrival_nodes(*pr_nodes[:first])

    return run


def _run_ctx(name: str, event: object) -> dict[str, object]:
    """A check-run context with the workflow run's triggering event."""
    return {
        "__typename": "CheckRun",
        "name": name,
        "checkSuite": {"workflowRun": {"event": event}},
    }


def _run_contexts(
    ctxs: list[dict[str, object]],
    *,
    total: int | None = None,
    has_next: bool = False,
    cursor: str | None = None,
) -> dict[str, object]:
    return {
        "totalCount": len(ctxs) if total is None else total,
        "pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
        "nodes": list(ctxs),
    }
