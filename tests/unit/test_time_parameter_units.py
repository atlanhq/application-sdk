"""No new public time parameter without its unit in its name (FND-5639).

The SDK spells time parameters six ways (``_seconds``, ``_s``, ``_ms``,
``_millis``, ``_hours``, none). The cost is real: ``flush_otlp_logs`` took
milliseconds beside ``flush_console_logs`` in seconds, so ``flush_otlp_logs(5)``
waited 5 ms and could drop the last log batch at shutdown.

A public parameter of a public callable must not:

- end in ``_s`` or ``_millis`` (spell the unit out: ``_seconds``, ``_ms``), or
- be named bare ``timeout`` or ``interval`` unless it is typed ``timedelta``,
  which carries its own unit.

"Public" means a module path with no ``_``-prefixed segment, a function or
class whose name has no leading ``_``, and its methods (``__init__``
included). Nested functions are skipped.

The parameters below predate the rule. The list only shrinks: renaming one
(behind a deprecated keyword alias, per ``docs/standards/symbols.md``) must
remove it here, and a new one must not join it.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SDK_ROOT = _REPO_ROOT / "application_sdk"

_BARE_NAMES = frozenset({"timeout", "interval"})
_BANNED_SUFFIXES = ("_s", "_millis")

#: ``(file, qualified callable, parameter)``.
_Site = tuple[str, str, str]

#: Parameters that predate the rule. Do not add to it.
_LEGACY_SITES: frozenset[_Site] = frozenset(
    {
        ("application_sdk/app/base.py", "App.holding_progress", "timeout"),
        (
            "application_sdk/app/context.py",
            "TaskExecutionContext.holding_progress",
            "timeout",
        ),
        (
            "application_sdk/clients/base.py",
            "BaseClient.execute_http_get_request",
            "timeout",
        ),
        (
            "application_sdk/clients/base.py",
            "BaseClient.execute_http_post_request",
            "timeout",
        ),
        (
            "application_sdk/observability/background_loop.py",
            "BackgroundTask.wait",
            "timeout",
        ),
        (
            "application_sdk/observability/background_loop.py",
            "ObservabilityLoop.shutdown",
            "timeout",
        ),
        (
            "application_sdk/observability/console_sink.py",
            "ConsoleWriter.flush",
            "timeout",
        ),
        (
            "application_sdk/observability/console_sink.py",
            "flush_console_logs",
            "timeout",
        ),
        (
            "application_sdk/observability/logger_adaptor.py",
            "flush_otlp_logs",
            "timeout_millis",
        ),
        (
            "application_sdk/observability/pushgateway.py",
            "PushGatewayClient.__init__",
            "http_timeout_s",
        ),
        (
            "application_sdk/observability/pushgateway.py",
            "PushGatewayClient.__init__",
            "interval_s",
        ),
        (
            "application_sdk/observability/pushgateway.py",
            "PushGatewayClient.__init__",
            "shutdown_delete_delay_s",
        ),
        (
            "application_sdk/observability/pushgateway.py",
            "TemporalCoreCollector.__init__",
            "timeout_s",
        ),
        (
            "application_sdk/observability/resource_sampler.py",
            "ActivityShareLedger.begin",
            "now_s",
        ),
        (
            "application_sdk/observability/resource_sampler.py",
            "ActivityShareLedger.end",
            "now_s",
        ),
        (
            "application_sdk/observability/resource_sampler.py",
            "compute_deltas",
            "duration_s",
        ),
        (
            "application_sdk/observability/temporal_core_metrics.py",
            "fetch_core_metrics",
            "timeout_s",
        ),
        (
            "application_sdk/observability/temporal_core_metrics.py",
            "fetch_core_metrics_blocking",
            "timeout_s",
        ),
        ("application_sdk/testing/e2e/config.py", "AppConfig.__init__", "timeout"),
        ("application_sdk/testing/e2e/workflows.py", "wait_for_workflow", "timeout"),
        (
            "application_sdk/testing/integration/client.py",
            "IntegrationTestClient.__init__",
            "timeout",
        ),
    }
)


def _is_public_module(path: Path) -> bool:
    parts = path.relative_to(_REPO_ROOT).with_suffix("").parts
    return not any(
        part.startswith("_") and part not in ("__init__", "__main__") for part in parts
    )


def _public_callables(
    tree: ast.Module,
) -> Iterator[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]]:
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not node.name.startswith("_"):
                yield node.name, node
        elif isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
            yield from _public_methods(node, node.name)


def _public_methods(
    cls: ast.ClassDef, prefix: str
) -> Iterator[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]]:
    """Public methods of *cls*, and of its public nested classes, recursively."""
    for item in cls.body:
        if isinstance(item, ast.ClassDef) and not item.name.startswith("_"):
            yield from _public_methods(item, f"{prefix}.{item.name}")
        elif isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            dunder = item.name.startswith("__") and item.name.endswith("__")
            if item.name == "__init__" or not (item.name.startswith("_") or dunder):
                yield f"{prefix}.{item.name}", item


def _violates(arg: ast.arg) -> bool:
    name = arg.arg
    if name.startswith("_"):
        return False
    if name.endswith(_BANNED_SUFFIXES):
        return True
    if name in _BARE_NAMES:
        annotation = ast.unparse(arg.annotation) if arg.annotation else ""
        return "timedelta" not in annotation
    return False


def _sites() -> set[_Site]:
    found: set[_Site] = set()
    for path in sorted(_SDK_ROOT.rglob("*.py")):
        if not _is_public_module(path):
            continue
        rel = path.relative_to(_REPO_ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
        for qualname, func in _public_callables(tree):
            args = func.args
            for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs):
                if _violates(arg):
                    found.add((rel, qualname, arg.arg))
    return found


def test_no_new_time_parameter_without_a_unit() -> None:
    new = sorted(_sites() - _LEGACY_SITES)
    assert not new, (
        "Public time parameters must name their unit: use a `_seconds` (or `_ms`) "
        "suffix, or type a bare `timeout`/`interval` as `timedelta`. New sites:\n"
        + "\n".join(f"  {f}: {q}({p})" for f, q, p in new)
    )


def test_legacy_list_only_shrinks() -> None:
    gone = sorted(_LEGACY_SITES - _sites())
    assert not gone, (
        "These parameters no longer violate the rule; remove them from "
        "_LEGACY_SITES:\n" + "\n".join(f"  {f}: {q}({p})" for f, q, p in gone)
    )


def test_guard_flags_each_banned_shape() -> None:
    tree = ast.parse(
        "def f(a_s, b_millis, timeout, interval: float, ok_seconds, ok_ms,\n"
        "      t: int, *, timeout_seconds: float = 1.0) -> None: ...\n"
        "def g(timeout: timedelta, interval: 'datetime.timedelta | None') -> None: ...\n"
    )
    flagged = [
        arg.arg
        for _, func in _public_callables(tree)
        for arg in (*func.args.args, *func.args.kwonlyargs)
        if _violates(arg)
    ]
    assert flagged == ["a_s", "b_millis", "timeout", "interval"]


def test_guard_reaches_methods_of_public_nested_classes() -> None:
    tree = ast.parse(
        "class Outer:\n"
        "    class Inner:\n"
        "        def wait(self, timeout_s: float) -> None: ...\n"
        "    class _Hidden:\n"
        "        def wait(self, timeout_s: float) -> None: ...\n"
    )
    flagged = [
        (qualname, arg.arg)
        for qualname, func in _public_callables(tree)
        for arg in func.args.args
        if _violates(arg)
    ]
    assert flagged == [("Outer.Inner.wait", "timeout_s")]
