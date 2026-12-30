"""The SDK's declared dependencies and its imports agree, in both directions.

* Every third-party module ``application_sdk/`` imports is declared — as a core
  dependency or in an extra — so an import never works only because some other
  package happens to bring it along today.
* Every core dependency has an import site, so nothing ships to every connector
  that the SDK never uses.
* Every extra requirement is imported, is a core dependency (a compatibility
  alias), or names the SDK itself.
* Every ``[tool.uv].constraint-dependencies`` entry constrains a package that is
  actually in the lock.

Imports are read statically (``ast``), including function-level ones, so the
check needs no extra installed.
"""

from __future__ import annotations

import ast
import sys
import tomllib
from functools import cache
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[2]
SDK_DIR = ROOT / "application_sdk"
SELF = "atlan-application-sdk"

#: Import name (dotted prefix) -> the distribution that provides it, where the
#: two differ. Longest prefix wins; anything not listed maps to its top-level
#: name with ``_`` -> ``-``, or, under a namespace root, to
#: ``<root>-<second segment>`` (``azure.core`` -> ``azure-core``).
IMPORT_DIST: dict[str, str] = {
    "yaml": "pyyaml",
    "dotenv": "python-dotenv",
    "pyatlan_v9": "pyatlan",
    # opentelemetry-api's own modules. Only these map to it: other distributions
    # share the namespace (opentelemetry.proto is opentelemetry-proto), so an
    # unlisted submodule must not fall back to the api.
    "opentelemetry": "opentelemetry-api",
    "opentelemetry.trace": "opentelemetry-api",
    "opentelemetry.metrics": "opentelemetry-api",
    "opentelemetry.logs": "opentelemetry-api",
    "opentelemetry.context": "opentelemetry-api",
    "opentelemetry.exporter.otlp.proto.grpc": "opentelemetry-exporter-otlp-proto-grpc",
    "opentelemetry.exporter.prometheus": "opentelemetry-exporter-prometheus",
    "opentelemetry.instrumentation.fastapi": "opentelemetry-instrumentation-fastapi",
    "psycopg2": "psycopg2-binary",
}

#: Namespace packages that several distributions install into.
NAMESPACE_ROOTS = frozenset({"opentelemetry", "google", "azure"})

#: Distributions that are the documented API of a declared one, so importing
#: them rests on that declaration. Not a place for "it arrives transitively":
#: typing_extensions arrived via pydantic and was declared anyway, because it is
#: not part of pydantic's API.
PROVIDED_BY: dict[str, str] = {
    "pydantic-core": "pydantic",  # pydantic's own core (PydanticCustomError, ...)
    "botocore": "boto3",  # boto3's exceptions and config types are botocore's
    "azure-core": "azure-identity",  # azure-identity credentials are azure-core types
}

#: Imported only by code that runs inside the consuming app's environment,
#: which installs them itself.
CONSUMER_SUPPLIED: dict[str, str] = {
    "pytest": "application_sdk.testing runs under the app's test runner",
    "pytest-asyncio": "application_sdk.testing fixtures, under the app's test runner",
    "hypothesis": "application_sdk.testing.hypothesis strategies, for the app's tests",
    "fastavro": "store-assert's Avro RECORDS check reads the Avro the app writes, with the app's fastavro",
    "psycopg": "sql_typecasters attaches to the Postgres driver the app ships",
    "psycopg2-binary": "sql_typecasters attaches to the Postgres driver the app ships",
}

#: Core dependencies with no import site, and why they are declared anyway.
NO_IMPORT_SITE: dict[str, str] = {
    "atlan-application-sdk-api": "ships part of application_sdk/ itself",
    "anyio": "published CVE floor on an httpx / starlette dependency",
    "authlib": "published CVE floor on a pyatlan dependency",
    "protobuf": "published CVE floor on a temporalio / opentelemetry dependency",
    "pyjwt": "published CVE floor on an azure-identity dependency",
    "python-multipart": "fastapi imports it for File/Form parsing; carries a CVE floor",
    "urllib3": "published CVE floor on a requests (pyatlan) dependency",
}

#: CVE floors the SDK publishes, by distribution. Every core, constraint and
#: api-wheel requirement for each must hold this floor, so a downgrade that moves
#: all three together still fails (the parity tests only check they agree).
PUBLISHED_CVE_FLOORS: dict[str, str] = {
    "anyio": "4.14.2",
    "python-multipart": "0.0.31",
    "urllib3": "2.8.0",
}

#: Extra requirements with no import site, and why the extra carries them.
EXTRA_NO_IMPORT_SITE: dict[str, str] = {
    "dnspython": "[mcp]: published CVE floor on a fastmcp -> email-validator dependency",
    "fastmcp-slim": "[mcp]: published CVE floor on the package fastmcp wraps",
    "httpx2": "[tests]: starlette's TestClient transport, for the app's own tests",
}


@cache
def _pyproject() -> dict:
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def _names(reqs: list[str]) -> set[str]:
    return {canonicalize_name(Requirement(r).name) for r in reqs}


def _core() -> set[str]:
    return _names(_pyproject()["project"]["dependencies"])


def _extras() -> dict[str, set[str]]:
    extras = _pyproject()["project"].get("optional-dependencies", {})
    return {extra: _names(reqs) for extra, reqs in extras.items()}


def _type_checking_only(node: ast.If) -> bool:
    return ast.unparse(node.test).strip() in ("TYPE_CHECKING", "typing.TYPE_CHECKING")


def _module_imports(tree: ast.AST) -> list[str]:
    """Absolute imported module names, outside ``if TYPE_CHECKING:`` blocks."""
    found: list[str] = []

    def visit(node: ast.AST) -> None:
        if isinstance(node, ast.If) and _type_checking_only(node):
            for child in node.orelse:
                visit(child)
            return
        if isinstance(node, ast.Import):
            found.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.append(node.module)
        for child in ast.iter_child_nodes(node):
            visit(child)

    visit(tree)
    return found


#: Stdlib modules newer than the oldest supported Python, so absent from
#: ``sys.stdlib_module_names`` on it; the SDK imports them behind a version check.
_NEWER_STDLIB = frozenset({"annotationlib"})  # 3.14


def _dist_for(module: str) -> str | None:
    """The distribution behind ``module``, or None for stdlib / the SDK itself."""
    top = module.split(".")[0]
    if (
        top in sys.stdlib_module_names
        or top in _NEWER_STDLIB
        or top in ("application_sdk", "__future__")
    ):
        return None
    parts = module.split(".")
    # Under a namespace root, a submodule must match at least two segments; only
    # the bare root ("from opentelemetry import trace") may match the root key.
    shortest = 2 if top in NAMESPACE_ROOTS and len(parts) > 1 else 1
    for i in range(len(parts), shortest - 1, -1):
        prefix = ".".join(parts[:i])
        if prefix in IMPORT_DIST:
            return IMPORT_DIST[prefix]
    if shortest == 2:
        return canonicalize_name(f"{top}-{parts[1]}")
    return canonicalize_name(top)


@cache
def _imported() -> dict[str, list[str]]:
    """``{distribution: [file:line, ...]}`` for every third-party import."""
    sites: dict[str, list[str]] = {}
    for path in sorted(SDK_DIR.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for module in _module_imports(tree):
            dist = _dist_for(module)
            if dist is not None:
                sites.setdefault(dist, []).append(str(path.relative_to(ROOT)))
    return sites


def _declared() -> set[str]:
    return _core() | {name for names in _extras().values() for name in names}


def test_every_import_is_declared() -> None:
    declared = _declared()
    undeclared = {
        dist: sorted(set(files))[:3]
        for dist, files in _imported().items()
        if dist not in declared
        and dist not in PROVIDED_BY
        and dist not in CONSUMER_SUPPLIED
    }
    assert not undeclared, (
        "application_sdk/ imports packages pyproject.toml does not declare "
        "(declare them, or map the import name in IMPORT_DIST): "
        f"{undeclared}"
    )


def test_every_core_dependency_is_imported() -> None:
    imported = set(_imported())
    unused = sorted(_core() - imported - set(NO_IMPORT_SITE))
    assert not unused, (
        "core dependencies with no import site in application_sdk/ "
        f"(drop them, or record why in NO_IMPORT_SITE): {unused}"
    )


def test_every_extra_requirement_is_imported_or_an_alias() -> None:
    imported, core = set(_imported()), _core()
    unused = {
        extra: sorted(names - imported - core - {SELF} - set(EXTRA_NO_IMPORT_SITE))
        for extra, names in _extras().items()
        if names - imported - core - {SELF} - set(EXTRA_NO_IMPORT_SITE)
    }
    assert not unused, f"extra requirements nothing imports: {unused}"


def test_the_exception_tables_have_not_gone_stale() -> None:
    """Each entry still describes something true, so the tables cannot rot."""
    imported, core, declared = set(_imported()), _core(), _declared()
    assert sorted(set(NO_IMPORT_SITE) - core) == [], "not core dependencies"
    assert sorted(set(NO_IMPORT_SITE) & imported) == [], "these have an import site"
    extra_reqs = {name for names in _extras().values() for name in names}
    assert sorted(set(EXTRA_NO_IMPORT_SITE) - extra_reqs) == [], (
        "not extra requirements"
    )
    assert sorted(set(EXTRA_NO_IMPORT_SITE) & imported) == [], (
        "these have an import site"
    )
    assert sorted(set(PROVIDED_BY) - imported) == [], "PROVIDED_BY: not imported"
    assert sorted(set(PROVIDED_BY) & declared) == [], "PROVIDED_BY: now declared"
    assert sorted(set(PROVIDED_BY.values()) - declared) == []
    assert sorted(set(CONSUMER_SUPPLIED) - imported) == [], "not imported"
    assert sorted(set(IMPORT_DIST.values()) - imported) == [], "IMPORT_DIST unused"


def test_every_uv_constraint_names_a_locked_package() -> None:
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    locked = {canonicalize_name(p["name"]) for p in lock["package"]}
    constraints = _pyproject()["tool"]["uv"].get("constraint-dependencies", [])
    dead = sorted(_names(constraints) - locked)
    assert not dead, f"[tool.uv].constraint-dependencies not in uv.lock: {dead}"


def _floor_violations(reqs: list[str], floors: dict[str, str]) -> list[str]:
    """Requirements for a floored distribution that admit a version below it."""
    problems = []
    for req in reqs:
        parsed = Requirement(req)
        floor = floors.get(canonicalize_name(parsed.name))
        if floor is None:
            continue
        lows = [Version(s.version) for s in parsed.specifier if s.operator == ">="]
        if not lows or max(lows) < Version(floor):
            problems.append(f"{req!r} admits a version below {floor}")
    return problems


def test_published_cve_floors_hold_in_the_sdk_constraints_and_api_wheel() -> None:
    root = _pyproject()
    api = tomllib.loads(
        (ROOT / "packages/api/pyproject.toml").read_text(encoding="utf-8")
    )
    core = root["project"]["dependencies"]
    assert sorted(set(PUBLISHED_CVE_FLOORS) - _names(core)) == [], (
        "a published CVE floor is not an SDK core dependency"
    )
    reqs = (
        core
        + root["tool"]["uv"].get("constraint-dependencies", [])
        + api["project"]["dependencies"]
    )
    assert _floor_violations(reqs, PUBLISHED_CVE_FLOORS) == []


def test_floor_violations_flags_a_lowered_or_missing_floor() -> None:
    floors = {"anyio": "4.14.2"}
    assert _floor_violations(["anyio>=4.14.2", "anyio>=5", "httpx>=0.1"], floors) == []
    assert _floor_violations(["anyio>=4.14.1", "anyio<5"], floors) == [
        "'anyio>=4.14.1' admits a version below 4.14.2",
        "'anyio<5' admits a version below 4.14.2",
    ]


def test_module_imports_skip_type_checking_and_relative_imports() -> None:
    src = (
        "import yaml\n"
        "from . import sibling\n"
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n    import pandas\nelse:\n    import msgspec\n"
        "def f():\n    from opentelemetry.sdk.trace import TracerProvider\n"
    )
    modules = _module_imports(ast.parse(src))
    assert modules == ["yaml", "typing", "msgspec", "opentelemetry.sdk.trace"]
    assert [_dist_for(m) for m in modules] == [
        "pyyaml",
        None,
        "msgspec",
        "opentelemetry-sdk",
    ]


def test_namespace_submodules_map_to_their_own_distribution() -> None:
    """An unlisted opentelemetry submodule is not credited to opentelemetry-api."""
    assert _dist_for("opentelemetry") == "opentelemetry-api"
    assert _dist_for("opentelemetry.trace.span") == "opentelemetry-api"
    assert _dist_for("opentelemetry.sdk.trace") == "opentelemetry-sdk"
    proto = _dist_for("opentelemetry.proto.collector.metrics.v1")
    assert proto == "opentelemetry-proto"
    assert proto not in _declared()
    assert _dist_for("azure.core.exceptions") == "azure-core"
    assert _dist_for("google.auth.transport") == "google-auth"


#: Exception names whose handler turns a failed import into a fallback.
_IMPORT_ERRORS = frozenset({"ImportError", "ModuleNotFoundError"})


@cache
def _api_core() -> set[str]:
    api = tomllib.loads(
        (ROOT / "packages/api/pyproject.toml").read_text(encoding="utf-8")
    )
    return _names(api["project"]["dependencies"])


@cache
def _api_files() -> frozenset[str]:
    lines = (ROOT / "packages/api/api-files.txt").read_text().splitlines()
    return frozenset(ln for ln in lines if ln and not ln.startswith("#"))


def _core_for(rel_path: str) -> set[str]:
    """The distributions every install that ships ``rel_path`` is guaranteed.

    A file in the api wheel runs on the API host, which installs only the api
    distribution's core; any other file runs only under the SDK, whose core
    includes the api distribution's (it pins it).
    """
    if rel_path in _api_files():
        return _api_core()
    return _core() | _api_core()


def _import_error_names(tree: ast.AST) -> frozenset[str]:
    """Every name ``tree`` binds to ImportError or ModuleNotFoundError.

    The builtins themselves, plus aliases: ``from builtins import ImportError as
    Missing`` and ``Missing = ImportError`` (followed transitively).
    """
    names = set(_IMPORT_ERRORS)
    assigns: list[tuple[str, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "builtins":
            for alias in node.names:
                if alias.name in _IMPORT_ERRORS:
                    names.add(alias.asname or alias.name)
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Name):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    assigns.append((target.id, node.value.id))
    grew = True
    while grew:
        grew = False
        for target, source in assigns:
            if source in names and target not in names:
                names.add(target)
                grew = True
    return frozenset(names)


def _is_import_error(node: ast.expr, names: frozenset[str]) -> bool:
    if isinstance(node, ast.Name):
        return node.id in names
    # builtins.ImportError
    return (
        isinstance(node, ast.Attribute)
        and node.attr in _IMPORT_ERRORS
        and isinstance(node.value, ast.Name)
        and node.value.id == "builtins"
    )


def _catches_import_error(handler: ast.ExceptHandler, names: frozenset[str]) -> bool:
    if handler.type is None:
        return False
    types = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return any(_is_import_error(t, names) for t in types)


def _guarded_imports(tree: ast.AST) -> list[tuple[int, str]]:
    """``(line, module)`` for each import inside a ``try`` that catches ImportError."""
    names = _import_error_names(tree)
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Try | ast.TryStar):
            continue
        if not any(_catches_import_error(h, names) for h in node.handlers):
            continue
        for stmt in node.body:
            for module in _module_imports(stmt):
                found.append((stmt.lineno, module))
    return found


def _core_import_fallbacks() -> list[str]:
    sites: list[str] = []
    for path in sorted(SDK_DIR.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        core = _core_for(rel)
        for line, module in _guarded_imports(tree):
            dist = _dist_for(module)
            if dist is not None and dist in core:
                sites.append(f"{rel}:{line} ({module} -> {dist})")
    return sites


def test_no_import_fallback_for_a_core_dependency() -> None:
    """A core dependency is always installed, so an ImportError fallback for it
    is a dead, untestable branch: import it unconditionally."""
    sites = _core_import_fallbacks()
    assert not sites, (
        "try/except ImportError around a core dependency (import it "
        f"unconditionally and delete the fallback): {sites}"
    )


def test_guarded_imports_finds_imports_under_an_import_error_handler() -> None:
    src = (
        "try:\n    import rocksdict\nexcept ImportError:\n    rocksdict = None\n"
        "def f():\n    try:\n        from certifi import where\n"
        "    except (OSError, ModuleNotFoundError):\n        pass\n"
        "try:\n    import yaml\nexcept ValueError:\n    pass\n"
        "try:\n    import msgspec\nexcept ImportError:\n    pass\nelse:\n"
        "    import pyarrow\n"
    )
    assert sorted(_guarded_imports(ast.parse(src))) == [
        (2, "rocksdict"),
        (7, "certifi"),
        (15, "msgspec"),
    ]


def test_core_for_an_api_file_is_the_api_distributions_core() -> None:
    """obstore is SDK core but only an api extra, so an api file may guard it."""
    api_file = "application_sdk/storage/ops.py"
    assert api_file in _api_files()
    assert "obstore" not in _core_for(api_file)
    assert "certifi" in _core_for(api_file)
    assert "obstore" in _core_for("application_sdk/storage/binding.py")


def test_guarded_imports_resolves_aliased_import_error_handlers() -> None:
    src = (
        "import builtins\n"
        "from builtins import ImportError as Missing\n"
        "Gone = ModuleNotFoundError\n"
        "Absent = Gone\n"
        "try:\n    import rocksdict\nexcept Missing:\n    pass\n"
        "try:\n    import certifi\nexcept Absent:\n    pass\n"
        "try:\n    import msgspec\nexcept builtins.ImportError:\n    pass\n"
        "try:\n    import yaml\nexcept builtins.ValueError:\n    pass\n"
    )
    assert sorted(_guarded_imports(ast.parse(src))) == [
        (6, "rocksdict"),
        (10, "certifi"),
        (14, "msgspec"),
    ]
