"""P076 FetchFailuresNotWired — scoped fetch failures never reach Publish.

``record_fetch_failure(..., scope=...)`` tells Publish which part of the source could
not be read, so that it keeps the cached assets there.  Publish sees the record only if
the manifest hands it over: the publish node's args must hold ``fetch_failures_path``
and ``fetch_failure_count``, each read from that output of a node in the manifest
(``$.extract.outputs.fetch_failures_path``).  Without them the app looks protected and is not.

Fires once per app, at the first ``record_fetch_failure`` call that passes a ``scope``,
when the generated manifests have a publish node and none of them passes both args.
An unscoped record protects nothing, so it needs no wiring.

ponytail: one wired publish node clears the app, so a second publish node (lineage,
popularity) or a second entrypoint left unwired is not reported: which node publishes
the assets under a recorded scope is not visible here.  Grade each node if an app wires
one and forgets another that matters.

Inline suppression: ``# conformance: ignore[P076] <reason>`` on the call.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

from conformance.suite.checks._ast_common import (
    _parse_directives,
    discover,
    leaf_name,
    make_cli_main,
    make_finding,
    parse_module,
    read_source,
    safe_read_json,
)
from conformance.suite.checks.sdr import _discover_manifests
from conformance.suite.schema.findings import Finding

SERIES = "P"
RULE_ID = "P076"

__all__ = ["SERIES", "discover", "main", "scan_all"]

_ARGS = ("fetch_failures_path", "fetch_failure_count")


def _is_wired(args: dict[str, object], nodes: list[str]) -> bool:
    """Whether both args read the matching output of a node in the same manifest."""
    return all(
        any(args.get(arg) == f"$.{node}.outputs.{arg}" for node in nodes)
        for arg in _ARGS
    )


def _publish_nodes_wired(root: Path) -> list[bool]:
    """Per publish-app node in the generated manifests, whether it is wired."""
    found: list[bool] = []
    for manifest in _discover_manifests(root):
        data = safe_read_json(manifest)
        dag = data.get("dag") if isinstance(data, dict) else None
        if not isinstance(dag, dict):
            continue
        for node in dag.values():
            if not isinstance(node, dict) or node.get("app_name") != "publish":
                continue
            inputs = node.get("inputs")
            args = inputs.get("args") if isinstance(inputs, dict) else None
            found.append(isinstance(args, dict) and _is_wired(args, list(dag)))
    return found


def _scoped_call(tree: ast.Module) -> ast.Call | None:
    """The first ``record_fetch_failure`` call that passes a ``scope``."""
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and leaf_name(node.func) == "record_fetch_failure"
        and any(
            keyword.arg == "scope"
            and not (
                isinstance(keyword.value, ast.Constant) and keyword.value.value is None
            )
            for keyword in node.keywords
        )
    ]
    return min(calls, key=lambda call: call.lineno, default=None)


def scan_all(paths: list[Path], root: Path) -> list[Finding]:
    """Emit P076 at the app's first scoped record when no publish node receives it."""
    wired = _publish_nodes_wired(root)
    if not wired or any(wired):
        return []
    for path in sorted(paths):
        source = read_source(path, root)
        if source is None or "record_fetch_failure" not in source[0]:
            continue
        text, uri = source
        try:
            call = _scoped_call(parse_module(text, uri))
        except (SyntaxError, ValueError):
            continue
        if call is not None:
            return [
                make_finding(
                    filename=uri,
                    rule_id=RULE_ID,
                    node=call,
                    message=(
                        "records a scoped fetch failure, but no publish node in the "
                        "generated manifest passes both fetch_failures_path and "
                        "fetch_failure_count, so Publish still deletes the assets under "
                        "that scope. In the contract, map both args of the publish node "
                        "that publishes these assets to the extract node's outputs "
                        "($.extract.outputs.fetch_failures_path and "
                        "$.extract.outputs.fetch_failure_count), then regenerate."
                    ),
                    directives=_parse_directives(text),
                )
            ]
    return []


main = make_cli_main(
    scan_all=scan_all,
    description="P076: scoped fetch failures must reach the publish node.",
)

if __name__ == "__main__":
    sys.exit(main())
