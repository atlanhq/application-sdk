"""D020 — orjson resolved in the app's ``uv.lock``, and which packages pull it in.

D019 reads ``pyproject.toml``, so it sees only orjson the app declares itself.
Most of the fleet never declared it: it arrives through
``atlan-application-sdk`` / ``atlan-application-sdk-api`` before the release
that dropped it, or through a third-party library.  The lock is the one file
that records both, so this rule reads it.
"""

from __future__ import annotations

import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from packaging.version import InvalidVersion, Version

from conformance.suite.checks._ast_common import (
    parse_toml_suppressions,
    safe_read_text,
)
from conformance.suite.schema.findings import Finding

from ._common import (
    ORJSON_FREE_SDK_VERSION,
    RULE_D020,
    SDK_ORJSON_PARENTS,
    _make_finding,
    _normalise_name,
    _project_name,
)
from ._index import _uv_config_anchor

_ORJSON = "orjson"

#: The ``[tool.uv]`` override that removes orjson from every resolution: a
#: marker no interpreter satisfies.  Shown verbatim in the finding.
ORJSON_OVERRIDE = "override-dependencies = [\"orjson; python_version < '0'\"]"


@dataclass(frozen=True)
class _Parent:
    """A locked package with an edge to orjson."""

    name: str
    version: str | None
    kind: str  # "own" | "sdk" | "other"

    @property
    def label(self) -> str:
        return f"{self.name} {self.version}" if self.version else self.name


def _edges(pkg: Mapping[str, Any]) -> list[object]:
    """Every dependency edge a locked package records.

    ``dependencies``, every ``optional-dependencies`` group and every
    ``dev-dependencies`` group: uv writes an optional or dev group into the
    lock only when something activates it, so each is a path by which orjson
    gets installed somewhere (the runtime image, CI, a dev sync).
    ``[package.metadata]`` is deliberately not read — its ``requires-dist`` /
    ``requires-dev`` restate the same edges as specifiers.
    """
    edges: list[object] = []
    deps = pkg.get("dependencies")
    if isinstance(deps, list):
        edges.extend(deps)
    for key in ("optional-dependencies", "dev-dependencies"):
        groups = pkg.get(key)
        if isinstance(groups, dict):
            for group in groups.values():
                if isinstance(group, list):
                    edges.extend(group)
    return edges


def _inside(root: Path, rel: object) -> bool:
    """True when the lock-relative source path *rel* stays inside *root*."""
    if not isinstance(rel, str):
        return False
    base = root.resolve()
    target = (base / rel).resolve()
    return target == base or base in target.parents


def _is_project_package(
    pkg: Mapping[str, Any], app_name: str | None, root: Path
) -> bool:
    """True for a package built from this repo rather than fetched elsewhere.

    The app's own ``[project].name``, or a lock entry whose ``virtual`` /
    ``editable`` source lies inside the repo (the root project and workspace
    members).  orjson on one of those is declared in this repo's
    ``pyproject.toml`` files, which is D019's finding.  An editable source
    outside the repo — a sibling SDK checkout (``editable = "../sdk"``) — is
    not: D019 never reads its pyproject, so it is graded by name like any
    other parent.
    """
    if app_name is not None and _normalise_name(str(pkg.get("name", ""))) == app_name:
        return True
    source = pkg.get("source")
    if not isinstance(source, dict):
        return False
    return any(_inside(root, source.get(key)) for key in ("virtual", "editable"))


def _below_floor(version: str | None) -> bool:
    """True unless *version* is at or past :data:`ORJSON_FREE_SDK_VERSION`.

    PEP 440 ordering, so a pre-release of the floor (``3.68.0rc1``) is below
    it: a release candidate cut before the drop may still carry orjson, and
    the remedy is the final release.  An unreadable version is assumed old: a
    bump is the only remedy that could apply.
    """
    if version is None:
        return True
    try:
        return Version(version) < Version(ORJSON_FREE_SDK_VERSION)
    except InvalidVersion:
        return True


def _classify(pkg: Mapping[str, Any], app_name: str | None, root: Path) -> _Parent:
    name = _normalise_name(str(pkg.get("name", "")))
    raw_version = pkg.get("version")
    version = str(raw_version) if raw_version is not None else None
    if _is_project_package(pkg, app_name, root):
        return _Parent(name, version, "own")
    # An SDK at or past the floor that still pulls orjson is not something a
    # bump fixes, so it is graded like any other library.
    if name in SDK_ORJSON_PARENTS and _below_floor(version):
        return _Parent(name, version, "sdk")
    return _Parent(name, version, "other")


def orjson_parents(
    lock: Mapping[str, Any], app_name: str | None, root: Path
) -> tuple[bool, list[_Parent]]:
    """Return ``(orjson_locked, parents)`` for a parsed ``root/uv.lock``.

    *orjson_locked* is whether the lock carries an ``orjson`` package block —
    the presence D020 grades.  *parents* is every locked package with an edge
    to it, sorted by name, each classified as the app's own package, an SDK
    below :data:`ORJSON_FREE_SDK_VERSION`, or another library.
    """
    packages = lock.get("package")
    if not isinstance(packages, list):
        return False, []
    locked = False
    parents: dict[tuple[str, str | None], _Parent] = {}
    for pkg in packages:
        if not isinstance(pkg, dict):
            continue
        if _normalise_name(str(pkg.get("name", ""))) == _ORJSON:
            locked = True
            continue
        if any(
            isinstance(edge, dict)
            and _normalise_name(str(edge.get("name", ""))) == _ORJSON
            for edge in _edges(pkg)
        ):
            parent = _classify(pkg, app_name, root)
            parents[(parent.name, parent.version)] = parent
    return locked, sorted(parents.values(), key=lambda p: (p.name, p.version or ""))


def _verb(names: list[str], verb: str) -> str:
    return f"{verb}s" if len(names) == 1 else verb


def _message(parents: list[_Parent]) -> str:
    if parents:
        names = ", ".join(p.label for p in parents)
        head = f"uv.lock resolves orjson, pulled in by: {names}."
    else:
        head = (
            "uv.lock carries an orjson package that no locked package depends "
            "on. Run 'uv lock' to drop the stale entry."
        )
    remedies: list[str] = []
    sdk = [p for p in parents if p.kind == "sdk"]
    other = [p for p in parents if p.kind == "other"]
    own = [p for p in parents if p.kind == "own"]
    if sdk:
        names = sorted({p.name for p in sdk})
        remedies.append(
            f"{' and '.join(names)} below {ORJSON_FREE_SDK_VERSION} still "
            f"{_verb(names, 'depend')} on orjson: bump "
            f"atlan-application-sdk to >={ORJSON_FREE_SDK_VERSION} in "
            "[project.dependencies] and run 'uv lock'."
        )
    if other:
        names = sorted({p.name for p in other})
        remedies.append(
            f"{', '.join(names)} {_verb(names, 'depend')} on orjson "
            f"outside the SDK: add `[tool.uv] {ORJSON_OVERRIDE}` to "
            "pyproject.toml and run 'uv lock' (only if that library runs "
            "without orjson; run the tests), or move that library off orjson."
        )
    if own:
        names = sorted({p.name for p in own})
        remedies.append(
            f"{', '.join(names)} {'is' if len(names) == 1 else 'are'} built "
            f"from this repo and {_verb(names, 'declare')} orjson: remove it "
            "from pyproject.toml "
            "(see D019)."
        )
    return " ".join([head, *remedies])


def _scan_orjson_lock(root: Path, text: str, rel_pyproject: str) -> list[Finding]:
    """D020: at most one finding when ``root/uv.lock`` resolves orjson.

    Anchored on ``pyproject.toml``, like D013: uv rewrites the lock wholesale,
    so a ``# conformance: ignore[D020]`` written into it would not survive.  The
    anchor is uv's configuration in the pyproject (first ``[[tool.uv.index]]``,
    else ``[tool.uv]``, else line 1) — also where the override remedy goes.

    A missing, unreadable or unparseable lock never manufactures a finding.
    """
    lock_text = safe_read_text(root / "uv.lock")
    if lock_text is None:
        return []
    try:
        lock = tomllib.loads(lock_text)
    except tomllib.TOMLDecodeError:
        return []

    raw_name = _project_name(text)
    app_name = _normalise_name(raw_name) if raw_name else None
    locked, parents = orjson_parents(lock, app_name, root)
    if not locked:
        return []

    return [
        _make_finding(
            rule_id=RULE_D020,
            file=rel_pyproject,
            line=_uv_config_anchor(text),
            column=1,
            message=_message(parents),
            suppressions=parse_toml_suppressions(text),
        )
    ]
