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
from pathlib import Path

from conformance.suite.checks._ast_common import make_scan_path
from conformance.suite.schema.findings import Finding

SERIES = "C"
RULE_ID = "C005"

_PRE_COMMIT = ".pre-commit-config.yaml"
_PYPROJECT = "pyproject.toml"

_HOOK_REPO = re.compile(r"^\s*-?\s*repo:\s*['\"]?\S*/isort(\.git)?/?['\"]?\s*(#.*)?$")
_HOOK_ID = re.compile(r"^\s*-?\s*id:\s*['\"]?isort['\"]?\s*(#.*)?$")
_TOOL_TABLE = re.compile(r"^\s*\[tool\.isort(\.[^\]]*)?\]\s*(#.*)?$")
# A requirement string: "isort", "isort>=5", "isort[colors]>=5", "isort ; python_version..."
_REQUIREMENT = re.compile(r"""^\s*['"]isort\s*([<>=!~\[;@(]|['"])""")

_FIX = (
    "Remove it and let ruff be the only sorter (see atlan-openapi-app); "
    "see programs/areas/ci.prose.md."
)


def discover(root: Path) -> list[Path]:
    """Return the two config files (whether or not they exist)."""
    return [root / _PRE_COMMIT, root / _PYPROJECT]


def _finding(rel: str, line: int, message: str) -> Finding:
    return Finding(rule_id=RULE_ID, file=rel, line=line, column=1, message=message)


def _scan_pre_commit(rel: str, text: str) -> list[Finding]:
    findings: list[Finding] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if _HOOK_REPO.match(line):
            findings.append(
                _finding(rel, number, f"pre-commit runs the isort repo. {_FIX}")
            )
        elif _HOOK_ID.match(line):
            findings.append(
                _finding(rel, number, f"pre-commit has an isort hook. {_FIX}")
            )
    return findings


def _scan_pyproject(rel: str, text: str) -> list[Finding]:
    findings: list[Finding] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if _TOOL_TABLE.match(line):
            findings.append(
                _finding(rel, number, f"pyproject.toml has [tool.isort]. {_FIX}")
            )
        elif _REQUIREMENT.match(line):
            findings.append(
                _finding(rel, number, f"isort is a declared dependency. {_FIX}")
            )
    return findings


def scan_text(text: str, uri: str) -> list[Finding]:
    """Return the C005 findings for the text of one of the two config files."""
    name = uri.rsplit("/", 1)[-1]
    if name == _PRE_COMMIT:
        return _scan_pre_commit(uri, text)
    if name == _PYPROJECT:
        return _scan_pyproject(uri, text)
    return []


scan_path = make_scan_path(scan_text)
