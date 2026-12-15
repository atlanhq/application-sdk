"""Guard: no fixed ``asyncio.sleep`` right before a Temporal interaction in integration tests.

A query sent before the workflow's first task completes can fail, and how long
that task takes depends on the machine. A test that sleeps a fixed time and then
reads a query once fails on a slow runner for a timing reason; it must poll with
a deadline (``tests/integration/_query_poll.query_until``) instead.

Updates and signals are delivered with a workflow task, so a sleep before one
waits for nothing and only slows the run.

The guard parses every file under ``tests/integration/`` and fails on an
``await asyncio.sleep(...)`` statement whose next statement in the same block
calls ``.query(``, ``.execute_update(``, ``.start_update(`` or ``.signal(``.
A sleep inside a poll loop is not flagged: the statement after it is the loop
back-edge, not an interaction.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_INTEGRATION_DIR = _REPO_ROOT / "tests" / "integration"

_INTERACTION_METHODS = frozenset({"query", "execute_update", "start_update", "signal"})
_BLOCK_FIELDS = ("body", "orelse", "finalbody")


def _is_asyncio_sleep(stmt: ast.stmt) -> bool:
    """Return whether ``stmt`` is exactly ``await asyncio.sleep(...)``."""
    if not (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Await)):
        return False
    call = stmt.value.value
    return (
        isinstance(call, ast.Call)
        and isinstance(call.func, ast.Attribute)
        and call.func.attr == "sleep"
        and isinstance(call.func.value, ast.Name)
        and call.func.value.id == "asyncio"
    )


def _leading_statement(stmt: ast.stmt) -> ast.stmt:
    """Unwrap ``with``/``async with`` to the first statement it runs.

    ``with pytest.raises(...): await handle.execute_update(...)`` is still an
    update sent straight after the sleep.
    """
    while isinstance(stmt, (ast.With, ast.AsyncWith)) and stmt.body:
        stmt = stmt.body[0]
    return stmt


def _calls_interaction(stmt: ast.stmt) -> str | None:
    """Return the interaction method ``stmt`` calls, if any."""
    stmt = _leading_statement(stmt)
    # A compound statement (loop, if, try) is not "directly followed by" an
    # interaction; only inspect simple statements.
    if not isinstance(
        stmt,
        (ast.Expr, ast.Assign, ast.AnnAssign, ast.AugAssign, ast.Assert, ast.Return),
    ):
        return None
    for node in ast.walk(stmt):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in _INTERACTION_METHODS
        ):
            return node.func.attr
    return None


def find_sleep_before_interaction(source: str) -> list[tuple[int, str]]:
    """Return ``(line, method)`` for each sleep directly followed by an interaction.

    Args:
        source: Python source to scan.

    Returns:
        The line of each offending ``asyncio.sleep`` and the interaction method
        called by the statement after it, in source order.
    """
    hits: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(source)):
        blocks = [getattr(node, name, None) for name in _BLOCK_FIELDS]
        if isinstance(node, ast.Try):
            blocks.extend(handler.body for handler in node.handlers)
        for block in blocks:
            if not isinstance(block, list):
                continue
            for current, following in zip(block, block[1:], strict=False):
                if not _is_asyncio_sleep(current):
                    continue
                method = _calls_interaction(following)
                if method is not None:
                    hits.append((current.lineno, method))
    return sorted(hits)


def test_no_fixed_sleep_before_temporal_interaction_in_integration_tests() -> None:
    offenders = []
    for path in sorted(_INTEGRATION_DIR.rglob("*.py")):
        for line, method in find_sleep_before_interaction(
            path.read_text(encoding="utf-8")
        ):
            offenders.append(f"{path.relative_to(_REPO_ROOT)}:{line} -> .{method}(")
    assert not offenders, (
        "asyncio.sleep directly before a Temporal interaction. Poll a query "
        "with tests/integration/_query_poll.query_until; drop the sleep before "
        "an update or signal:\n" + "\n".join(offenders)
    )


def test_guard_scans_the_integration_tier() -> None:
    # A wrong path would make the guard above pass vacuously.
    assert (_INTEGRATION_DIR / "test_workflow_interaction_cookbook.py").is_file()


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (
            "async def t(handle):\n"
            "    await asyncio.sleep(0.2)\n"
            "    mid = await handle.query('progress')\n",
            [(2, "query")],
        ),
        (
            "async def t(handle):\n"
            "    await asyncio.sleep(0.2)\n"
            "    await handle.signal('go')\n",
            [(2, "signal")],
        ),
        (
            "async def t(handle):\n"
            "    async with w:\n"
            "        await asyncio.sleep(0.2)\n"
            "        with pytest.raises(E):\n"
            "            await handle.execute_update('u', x)\n",
            [(3, "execute_update")],
        ),
        (
            "async def t(handle):\n"
            "    await asyncio.sleep(0.2)\n"
            "    assert (await handle.execute_update('u', x))['ok']\n",
            [(2, "execute_update")],
        ),
    ],
    ids=["query", "signal", "update-inside-raises", "update-in-assert"],
)
def test_guard_flags_sleep_before_interaction(
    source: str, expected: list[tuple[int, str]]
) -> None:
    assert find_sleep_before_interaction(source) == expected


@pytest.mark.parametrize(
    "source",
    [
        # Poll loop: the sleep is the last statement of the loop body.
        "async def t(handle):\n"
        "    while True:\n"
        "        if (await handle.query('q'))['ok']:\n"
        "            break\n"
        "        await asyncio.sleep(0.1)\n",
        # Sleep followed by unrelated work.
        "async def t(handle):\n    await asyncio.sleep(0.05)\n    writer.flush()\n",
        # Interaction not directly after the sleep.
        "async def t(handle):\n"
        "    await asyncio.sleep(1)\n"
        "    x = 1\n"
        "    await handle.query('q')\n",
    ],
    ids=["poll-loop", "unrelated", "not-adjacent"],
)
def test_guard_ignores_other_sleeps(source: str) -> None:
    assert find_sleep_before_interaction(source) == []
