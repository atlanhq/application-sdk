"""No module under ``tests/`` reads another test root.

A guard that scans ``.github/scripts/tests`` or ``packages/conformance/tests``
from ``tests/`` runs only when ``sdk-gate.yaml``'s ``sdk`` filter matches, and
a PR that touches only those roots does not match it. Three guards were written
that way and each let a breaking change merge green: module size (FND-5877),
wall-clock asserts (FND-6119) and dead fixtures (FND-6148). All three now live
in ``.github/scripts/tests`` and run in the unconditional ``test-root guards``
job; this module stops a fourth from landing in ``tests/``.

It flags a string constant under ``tests/`` that names one of the other roots,
or a path under one, as a whole string (``".github/scripts/tests"``) or as a
``/`` chain of string parts (``REPO / ".github" / "scripts" / "tests"``).
Docstrings are prose and are not read.

When it fails, move the guard to ``.github/scripts/tests``, add it to the
``test-root guards`` job in ``scripts-tests.yaml``, and give it a
``test_this_guard_runs_on_every_pr`` (see ``_every_pr.py``).
"""

from __future__ import annotations

import ast
from pathlib import Path
from types import ModuleType

import pytest
import test_module_size
import test_no_dead_fixtures
import test_no_wall_clock_asserts
from _every_pr import assert_runs_on_every_pr

_REPO = Path(__file__).resolve().parents[3]

#: The test tree the ``sdk`` filter gates; a guard here runs only on its PRs.
_SDK_TREE = "tests"

_GUARDS = (test_module_size, test_no_dead_fixtures, test_no_wall_clock_asserts)


def _other_roots() -> frozenset[str]:
    """The roots the cross-root guards scan that lie outside ``tests/``."""
    roots = {
        root
        for guard in _GUARDS
        for root in guard._ROOTS
        if root != _SDK_TREE and not root.startswith(f"{_SDK_TREE}/")
    }
    assert roots, "the guards scan no root outside tests/; update _GUARDS"
    return frozenset(roots)


def _docstrings(module: ast.Module) -> set[int]:
    skip: set[int] = set()
    for node in ast.walk(module):
        if isinstance(
            node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
        ):
            first = node.body[0] if node.body else None
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                skip.add(id(first.value))
    return skip


def _path_parts(node: ast.expr) -> list[str] | None:
    """The string parts of a ``a / "b" / "c"`` chain, or None if it is not one.

    A non-string leftmost operand (``REPO``) is dropped; any other non-string
    part ends the chain.
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        right = _path_parts(node.right)
        if right is None:
            return None
        left = _path_parts(node.left)
        return (left or []) + right
    return None


def _normalise(path: str) -> str:
    return path.strip().removeprefix("./").rstrip("/")


def _reads_of_other_roots(
    source: str, name: str, roots: frozenset[str]
) -> list[tuple[int, str]]:
    """``(line, path)`` for each other-root path ``source`` names."""
    module = ast.parse(source, name)
    skip = _docstrings(module)
    found: list[tuple[int, str]] = []
    for node in ast.walk(module):
        if id(node) in skip or not isinstance(node, ast.Constant | ast.BinOp):
            continue
        parts = _path_parts(node)
        if not parts:
            continue
        path = _normalise("/".join(p.strip("/") for p in parts))
        if any(path == root or path.startswith(f"{root}/") for root in roots):
            found.append((node.lineno, path))
    # A chain is also walked as its sub-chains; report each line once, longest.
    best: dict[int, str] = {}
    for line, path in found:
        if len(path) > len(best.get(line, "")):
            best[line] = path
    return sorted(best.items())


def test_no_module_under_tests_reads_another_test_root() -> None:
    roots = _other_roots()
    files = sorted(
        p for p in (_REPO / _SDK_TREE).rglob("*.py") if "__pycache__" not in p.parts
    )
    assert files, f"nothing to scan under {_SDK_TREE}/"
    offenders = [
        f"{rel}:{line} {path}"
        for file in files
        for rel in [file.relative_to(_REPO).as_posix()]
        for line, path in _reads_of_other_roots(
            file.read_text(encoding="utf-8"), rel, roots
        )
    ]
    assert not offenders, (
        "a module under tests/ reads another test root, so a PR touching only "
        "that root never runs it; move it to .github/scripts/tests and the "
        f"test-root guards job: {offenders}"
    )


_ROOTS_UNDER_TEST = frozenset({".github/scripts/tests", "packages/conformance/tests"})


@pytest.mark.parametrize(
    "source",
    [
        # The dead-fixture guard's scan roots as they read in tests/unit.
        '_ROOTS = ("tests", ".github/scripts/tests", "packages/conformance/tests")',
        'ROOT = REPO / ".github" / "scripts" / "tests"',
        'ROOT = REPO / ".github/scripts" / "tests"',
        'p = "./packages/conformance/tests/"',
        'p = REPO / "packages" / "conformance" / "tests" / "conftest.py"',
    ],
)
def test_a_read_of_another_root_is_found(source: str) -> None:
    assert _reads_of_other_roots(source, "x.py", _ROOTS_UNDER_TEST)


@pytest.mark.parametrize(
    "source",
    [
        '"""Reads .github/scripts/tests, in prose."""',
        'p = REPO / ".github" / "scripts"',
        'p = REPO / "packages" / "conformance" / "conformance"',
        'p = "tests/unit"',
        'p = ".github/scripts/tests_extra"',
    ],
)
def test_other_paths_are_not_found(source: str) -> None:
    assert not _reads_of_other_roots(source, "x.py", _ROOTS_UNDER_TEST)


def test_the_guards_roots_are_the_roots_under_test() -> None:
    """The fixed roots the detector tests use are the ones the guards scan."""
    assert _other_roots() == _ROOTS_UNDER_TEST


@pytest.mark.parametrize("guard", _GUARDS, ids=lambda g: g.__name__)
def test_every_cross_root_guard_runs_on_every_pr(guard: ModuleType) -> None:
    """Each guard listed in ``_GUARDS`` lives here and runs in an unconditional job."""
    assert guard.__file__ is not None
    path = Path(guard.__file__).resolve()
    assert path.parent == Path(__file__).resolve().parent, path
    assert_runs_on_every_pr(path.relative_to(_REPO).as_posix())


def test_this_guard_runs_on_every_pr() -> None:
    """An unconditional job runs this module too, not only the guards it lists.

    The suite's ``pytest`` job skips ``bump-version`` branches, and nothing
    stops one from adding a cross-root read under ``tests/``.
    """
    assert_runs_on_every_pr(Path(__file__).relative_to(_REPO).as_posix())
