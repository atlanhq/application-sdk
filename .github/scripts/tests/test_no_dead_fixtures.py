"""No fixture or support definition under the repo's test roots goes unused.

A fixture nothing requests, or a helper in a support module nothing calls,
still reads as part of the test surface: an author copying the integration
example was told the parent conftest provides ``load_credentials_from_env()``,
which an app's copy of that conftest never has (FND-5667). This probe walks
every ``.py`` file under the test roots and fails on

* a fixture (``@pytest.fixture`` / ``@pytest_asyncio.fixture``) that is not
  autouse and whose name nothing else in the test roots mentions, and
* a module-level function or class in a support module (any ``.py`` that is
  not a ``test_*.py`` module) that nothing else mentions.

"Mentions" is deliberately broad, so the probe only flags definitions that
are certainly dead: any identifier, attribute, parameter name, import name or
string constant equal to the name, in any file, other than the definition's
own ``name`` token. A fixture requested as a parameter, through
``usefixtures("...")`` or ``getfixturevalue("...")``, or a helper called,
imported or listed in ``__all__`` all count.

Pytest hooks (``pytest_*``) are exempt: pytest calls them by name. So are
the fixtures of ``tests/integration/_example``, a template authors copy into
their app, whose README lists its fixtures as starting points.

When it fails, delete the definition.

The guard lives here, in the CI script tests, and not in ``tests/unit``, for
the module-size guard's reason (FND-5877): it reads every test root, so it must
run whichever one a PR touches. In ``tests/unit`` it ran only when
``sdk-gate.yaml``'s ``sdk`` filter matched, which a change under
``.github/scripts/tests`` or ``packages/conformance/tests`` does not, so an
unused fixture there merged green and failed the next SDK PR (FND-6148).
``test_this_guard_runs_on_every_pr`` holds it to an unconditional job.
"""

from __future__ import annotations

import ast
import functools
from collections import Counter
from pathlib import Path

from _every_pr import assert_runs_on_every_pr

_REPO = Path(__file__).resolve().parents[3]
_ROOTS = ("tests", ".github/scripts/tests", "packages/conformance/tests")

#: Copied into an app as a starting point: scanned for mentions, but its own
#: fixtures are illustrations and need none.
_TEMPLATE_DIRS = ("tests/integration/_example/",)


@functools.cache
def _modules() -> dict[str, ast.Module]:
    modules: dict[str, ast.Module] = {}
    for root in _ROOTS:
        base = _REPO / root
        assert base.is_dir(), f"test root {root} is gone; update _ROOTS"
        for path in sorted(base.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            rel = path.relative_to(_REPO).as_posix()
            modules[rel] = ast.parse(path.read_text(encoding="utf-8"), rel)
    return modules


_FIXTURE_MODULES = frozenset({"pytest", "pytest_asyncio"})


def _fixture_aliases(module: ast.Module) -> frozenset[str]:
    """Bare names that mean ``fixture`` in ``module``.

    ``fixture`` itself, plus each ``from pytest import fixture as fx`` alias,
    so ``@fx`` is still read as a fixture. ``@pytest.fixture`` and
    ``@pt.fixture`` (``import pytest as pt``) are attributes named ``fixture``
    and need no alias.
    """
    names = {"fixture"}
    for node in ast.walk(module):
        if isinstance(node, ast.ImportFrom) and node.module in _FIXTURE_MODULES:
            names.update(
                a.asname for a in node.names if a.name == "fixture" and a.asname
            )
    return frozenset(names)


def _fixture_call(
    decorator: ast.expr, aliases: frozenset[str]
) -> tuple[bool, ast.Call | None]:
    """Whether ``decorator`` is a fixture decorator, and its call if called."""
    call = decorator if isinstance(decorator, ast.Call) else None
    target = call.func if call else decorator
    if isinstance(target, ast.Attribute):
        return target.attr == "fixture", call
    return isinstance(target, ast.Name) and target.id in aliases, call


def _keyword(call: ast.Call | None, key: str) -> ast.expr | None:
    if call is None:
        return None
    return next((kw.value for kw in call.keywords if kw.arg == key), None)


def _module_definitions(
    rel: str, module: ast.Module
) -> list[tuple[str, str, int, str]]:
    """``(kind, file, line, name)`` for each fixture and support definition."""
    found: list[tuple[str, str, int, str]] = []
    aliases = _fixture_aliases(module)
    for node in ast.walk(module):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        for decorator in node.decorator_list:
            is_fixture, call = _fixture_call(decorator, aliases)
            if not is_fixture:
                continue
            autouse = _keyword(call, "autouse")
            if isinstance(autouse, ast.Constant) and autouse.value is True:
                break
            alias = _keyword(call, "name")
            name = (
                alias.value
                if isinstance(alias, ast.Constant) and isinstance(alias.value, str)
                else node.name
            )
            found.append(("fixture", rel, node.lineno, name))
            break
    if Path(rel).name.startswith("test_"):
        return found
    for node in module.body:
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            continue
        if any(_fixture_call(d, aliases)[0] for d in node.decorator_list):
            continue
        found.append(("support", rel, node.lineno, node.name))
    return found


def _definitions() -> list[tuple[str, str, int, str]]:
    """Every fixture and support definition under the test roots."""
    return [
        definition
        for rel, module in _modules().items()
        for definition in _module_definitions(rel, module)
    ]


def _own_names(module: ast.Module) -> set[int]:
    """Nodes that name or describe a definition rather than use one.

    Docstrings (prose would otherwise keep any name with an ordinary word
    alive) and a fixture's own ``name="..."`` argument.
    """
    skip: set[int] = set()
    aliases = _fixture_aliases(module)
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
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            for decorator in node.decorator_list:
                is_fixture, call = _fixture_call(decorator, aliases)
                alias = _keyword(call, "name") if is_fixture else None
                if alias is not None:
                    skip.add(id(alias))
    return skip


@functools.cache
def _mentions() -> Counter[str]:
    """How often each name is mentioned, not counting definitions' own names."""
    counts: Counter[str] = Counter()
    for module in _modules().values():
        skip = _own_names(module)
        for node in ast.walk(module):
            if id(node) in skip:
                continue
            if isinstance(node, ast.Name):
                counts[node.id] += 1
            elif isinstance(node, ast.Attribute):
                counts[node.attr] += 1
            elif isinstance(node, ast.arg):
                counts[node.arg] += 1
            elif isinstance(node, ast.alias):
                counts[node.name.rsplit(".", 1)[-1]] += 1
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                # usefixtures("a", "b"), parametrize("a,b", ...), __all__.
                for token in node.value.replace(",", " ").split():
                    if token.isidentifier():
                        counts[token] += 1
    return counts


def test_no_fixture_or_support_definition_is_unused() -> None:
    definitions = _definitions()
    # An empty scan would pass on nothing. One test, not two, so the parse
    # runs once even when xdist puts tests on different workers.
    kinds = Counter(kind for kind, *_ in definitions)
    assert kinds["fixture"] > 0 and kinds["support"] > 0, kinds
    mentions = _mentions()
    dead = sorted(
        f"{rel}:{line} {kind} {name}"
        for kind, rel, line, name in definitions
        if not mentions[name]
        and not rel.startswith(_TEMPLATE_DIRS)
        and not name.startswith("pytest_")
    )
    assert not dead, (
        "fixtures nothing requests, or support definitions nothing uses; "
        f"delete them: {dead}"
    )


def test_an_aliased_fixture_decorator_is_still_a_fixture() -> None:
    """``@fx`` after ``from pytest import fixture as fx`` declares a fixture.

    Read as a plain decorator it would be skipped in a ``test_*.py`` module,
    and an unused fixture declared that way would never be checked.
    """
    module = ast.parse(
        "import pytest as pt\n"
        "from pytest import fixture as fx\n"
        "from pytest_asyncio import fixture as afx\n"
        "@fx\ndef plain(): ...\n"
        "@fx(scope='session')\ndef called(): ...\n"
        "@afx\nasync def asynchronous(): ...\n"
        "@pt.fixture\ndef attribute(): ...\n"
        "@fx(autouse=True)\ndef automatic(): ...\n"
    )
    found = {name for kind, _, _, name in _module_definitions("test_x.py", module)}
    assert found == {"plain", "called", "asynchronous", "attribute"}


def test_this_guard_runs_on_every_pr() -> None:
    """An unconditional job runs this module on every PR, unfiltered.

    A path filter on the workflow, or an ``if:`` on the job, would bring back
    the gap this module was moved here to close: a PR touching only one test
    root would skip the guard for it.
    """
    assert_runs_on_every_pr(Path(__file__).relative_to(_REPO).as_posix())
