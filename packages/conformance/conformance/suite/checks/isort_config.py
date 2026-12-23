"""C005 IsortAlongsideRuff — an app repo still configures isort.

Ruff formats, lints and sorts imports, so an isort hook beside it is a second
sorter that can disagree with the first. The SDK dropped isort in FND-4247 and
the reference apps (atlan-openapi-app, atlan-mysql-app) run ruff only.

One finding per sign of isort, so each can be suppressed or fixed on its own:

- ``.pre-commit-config.yaml``: a repo URL ending in ``/isort`` or a hook with
  ``id: isort``;
- ``pyproject.toml``: a ``[tool.isort]`` table;
- ``pyproject.toml``: a requirement for the ``isort`` package.

``[tool.ruff.lint.isort]`` is ruff's own import-sorting config, not isort, and
is never flagged. A repo that calls isort from its own scripts is not found:
the three signs above are the whole check.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from conformance.suite.checks._ast_common import (
    SuppressionsMap,
    make_scan_path,
    make_toml_finding,
    parse_toml_suppressions,
)
from conformance.suite.schema.findings import Finding

SERIES = "C"
RULE_ID = "C005"

_PRE_COMMIT = ".pre-commit-config.yaml"
_PYPROJECT = "pyproject.toml"

_HOOK_REPO = re.compile(r"^\s*-?\s*repo:\s*['\"]?\S*/isort(\.git)?/?['\"]?\s*(#.*)?$")
_ANY_REPO = re.compile(r"^\s*-?\s*repo:")
_HOOK_ID = re.compile(r"^\s*-?\s*id:\s*['\"]?isort['\"]?\s*(#.*)?$")
_TOOL_TABLE = re.compile(r"^\s*\[tool\.isort(\.[^\]]*)?\]\s*(#.*)?$")
# The distribution name at the head of a requirement string, e.g. "isort>=5",
# "isort[colors]>=5", "isort ; python_version >= '3.11'".
_REQ_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")

_FIX = (
    "Remove it and let ruff be the only sorter (see atlan-openapi-app); "
    "see programs/areas/ci.prose.md."
)


def discover(root: Path) -> list[Path]:
    """Return the two config files (whether or not they exist)."""
    return [root / _PRE_COMMIT, root / _PYPROJECT]


def _finding(
    rel: str, line: int, message: str, suppressions: SuppressionsMap
) -> Finding:
    return make_toml_finding(
        rule_id=RULE_ID,
        file=rel,
        line=line,
        column=1,
        message=message,
        suppressions=suppressions,
    )


def _scan_pre_commit(rel: str, text: str) -> list[Finding]:
    """One finding per isort hook: its repo line, or its id when the repo is local."""
    suppressions = parse_toml_suppressions(text)
    findings: list[Finding] = []
    in_isort_repo = False
    for number, line in enumerate(text.splitlines(), start=1):
        if _ANY_REPO.match(line):
            in_isort_repo = bool(_HOOK_REPO.match(line))
            if in_isort_repo:
                findings.append(
                    _finding(
                        rel,
                        number,
                        f"pre-commit runs the isort repo. {_FIX}",
                        suppressions,
                    )
                )
        elif _HOOK_ID.match(line) and not in_isort_repo:
            findings.append(
                _finding(
                    rel, number, f"pre-commit has an isort hook. {_FIX}", suppressions
                )
            )
    return findings


def _requirement_strings(data: dict) -> list[str]:
    """Every requirement string a pyproject declares, in any dependency list."""
    project = data.get("project", {})
    lists = [project.get("dependencies", [])]
    lists += list(project.get("optional-dependencies", {}).values())
    lists += list(data.get("dependency-groups", {}).values())
    return [r for items in lists for r in items if isinstance(r, str)]


def _is_isort(requirement: str) -> bool:
    match = _REQ_NAME.match(requirement)
    return bool(match) and re.sub(r"[-_.]+", "-", match.group(1)).lower() == "isort"


def _line_of(lines: list[str], requirement: str) -> int:
    """The 1-based line that spells *requirement* as a quoted string (else 1)."""
    needles = (f'"{requirement}"', f"'{requirement}'")
    for number, line in enumerate(lines, start=1):
        if any(needle in line for needle in needles):
            return number
    return 1


def _scan_pyproject(rel: str, text: str) -> list[Finding]:
    lines = text.splitlines()
    suppressions = parse_toml_suppressions(text)
    findings: list[Finding] = [
        _finding(rel, number, f"pyproject.toml has [tool.isort]. {_FIX}", suppressions)
        for number, line in enumerate(lines, start=1)
        if _TOOL_TABLE.match(line)
    ]
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return findings
    seen: set[int] = set()
    for requirement in _requirement_strings(data):
        if _is_isort(requirement):
            number = _line_of(lines, requirement)
            if number not in seen:
                seen.add(number)
                findings.append(
                    _finding(
                        rel,
                        number,
                        f"isort is a declared dependency. {_FIX}",
                        suppressions,
                    )
                )
    return sorted(findings, key=lambda f: f.line)


def scan_text(text: str, uri: str) -> list[Finding]:
    """Return the C005 findings for the text of one of the two config files."""
    name = uri.rsplit("/", 1)[-1]
    if name == _PRE_COMMIT:
        return _scan_pre_commit(uri, text)
    if name == _PYPROJECT:
        return _scan_pyproject(uri, text)
    return []


scan_path = make_scan_path(scan_text)
