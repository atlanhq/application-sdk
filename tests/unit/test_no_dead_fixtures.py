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
"""

from __future__ import annotations

import ast
import functools
from collections import Counter
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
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


def _fixture_call(decorator: ast.expr) -> tuple[bool, ast.Call | None]:
    """Whether ``decorator`` is a fixture decorator, and its call if called."""
    call = decorator if isinstance(decorator, ast.Call) else None
    target = call.func if call else decorator
    name = target.attr if isinstance(target, ast.Attribute) else None
    if isinstance(target, ast.Name):
        name = target.id
    return name == "fixture", call


def _keyword(call: ast.Call | None, key: str) -> ast.expr | None:
    if call is None:
        return None
    return next((kw.value for kw in call.keywords if kw.arg == key), None)


def _definitions() -> list[tuple[str, str, int, str]]:
    """``(kind, file, line, name)`` for every fixture and support definition."""
    found: list[tuple[str, str, int, str]] = []
    for rel, module in _modules().items():
        is_test_module = Path(rel).name.startswith("test_")
        for node in ast.walk(module):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for decorator in node.decorator_list:
                is_fixture, call = _fixture_call(decorator)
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
        if is_test_module:
            continue
        for node in module.body:
            if not isinstance(
                node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
            ):
                continue
            if any(_fixture_call(d)[0] for d in node.decorator_list):
                continue
            found.append(("support", rel, node.lineno, node.name))
    return found


def _own_names(module: ast.Module) -> set[int]:
    """Nodes that name or describe a definition rather than use one.

    Docstrings (prose would otherwise keep any name with an ordinary word
    alive) and a fixture's own ``name="..."`` argument.
    """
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
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            for decorator in node.decorator_list:
                is_fixture, call = _fixture_call(decorator)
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
    assert kinds["fixture"] > 100 and kinds["support"] > 100, kinds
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
