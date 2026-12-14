"""P074 AppNameNotDerived: every app name an app writes is derived from its marketplace name.

ADR-0026 makes ``app``, the marketplace name (``atlan.yaml`` ``name``), the one
name an app declares. Every other name is derived from it. This check compares
every name the repo commits with the derivation table (:mod:`._derivation`):

* the marketplace name's own shape;
* the name each leaf App class registers (:mod:`._code`);
* the workflow types, step names and task queues in the generated manifests,
  including another app's node filed under the wrong step name (:mod:`._manifest`);
* ``ATLAN_APPLICATION_NAME`` and the tests workflow's ``app-name``
  (:mod:`._config`);
* placeholders left unrendered in generated artifacts or Python literals, and
  log calls that pass ``app_name`` themselves.

It folds in P025 (App class vs ``atlan.yaml``), K009 (unrendered scaffold
placeholders), K013 (misattributed manifest node) and O005 (unrendered
``{app_name}`` literal). Their IDs stay in the catalog as pointers to P074.

A cross-artifact check, so the module defines only ``scan_all``.
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

from conformance.suite.checks import generated_freshness
from conformance.suite.checks._ast_common import (
    _IgnoreDirective,
    _parse_directives,
    discover_with_tests,
    make_cli_main,
)
from conformance.suite.checks._ast_common import discover as discover_code
from conformance.suite.checks.app_name_alignment._code_app_name import (
    _RawClassDef,
    resolve_leaf_classes,
    scan_file,
)
from conformance.suite.checks.optimizations._app_name_placeholder import check_o005
from conformance.suite.schema.findings import Finding

from ._anchor import ContractAnchor, resolve_anchor
from ._code import check_app_classes, check_log_calls
from ._config import check_config
from ._derivation import canonical_app_name, marketplace_name_problem
from ._manifest import check_manifests
from ._rule import ADR, RULE_ID, SUPPRESSION_POLICY

SERIES = "P"

__all__ = ["RULE_ID", "SERIES", "discover", "main", "scan_all"]

_ATLAN_YAML_NAME_RE = re.compile(r"^name\s*:\s*(?P<value>[^#\n]*)", re.MULTILINE)


def discover(root: Path) -> list[Path]:
    """Python sources under *root*, tests included (log calls are checked there too)."""
    return discover_with_tests(root)


def _marketplace_name(root: Path) -> str | None:
    """``atlan.yaml``'s top-level ``name``, or ``None`` when there is none."""
    path = root / "atlan.yaml"
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    m = _ATLAN_YAML_NAME_RE.search(text)
    if m is None:
        return None
    value = m.group("value").strip()
    if len(value) >= 2 and value[0] in "\"'" and value[0] == value[-1]:
        value = value[1:-1]
    return value or None


def _marketplace_finding(
    declared: str, problem: str, anchor: ContractAnchor
) -> Finding:
    return anchor.finding(
        discriminator="marketplace-name",
        message=(
            f"The marketplace name '{declared}' is not a valid app name: {problem}. "
            f"It is the one name every other app name is derived from, so it must "
            f"be plain lowercase-hyphenated, with no 'atlan-' prefix and no '-app' "
            f"suffix: here '{canonical_app_name(declared)}'. Set name in "
            f"'{anchor.file}' and regenerate; an existing app renames in one pinned "
            f"switch-over release (ADR-0026 rule 6). See {ADR}. "
            f"{SUPPRESSION_POLICY} Suppress with '{anchor.directive}' above line "
            f"{anchor.line} of '{anchor.file}'."
        ),
    )


def _code_files(root: Path, paths: list[Path]) -> set[Path]:
    """The non-test subset of *paths*: where App classes and literals are checked.

    The same walk P025 and O005 used, so moving them under P074 neither widens
    nor narrows what they scan.
    """
    code = {p.resolve() for p in discover_code(root)}
    return {p for p in paths if p.resolve() in code}


def scan_all(paths: list[Path], root: Path) -> list[Finding]:
    """Run P074 over the repo at *root*; *paths* are its Python sources."""
    findings: list[Finding] = []
    code_paths = _code_files(root, paths)
    raw: list[_RawClassDef] = []
    directives_by_file: dict[str, dict[int, _IgnoreDirective]] = {}

    for path in paths:
        try:
            text = path.read_text(encoding="utf-8")
            tree = ast.parse(text, filename=str(path))
        except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
            continue
        try:
            rel = path.relative_to(root).as_posix()
        except ValueError:
            rel = str(path)
        directives = _parse_directives(text)
        directives_by_file[rel] = directives
        findings.extend(check_log_calls(tree, rel, directives))
        if path in code_paths:
            findings.extend(check_o005(tree, rel, directives, rule_id=RULE_ID))
            if isinstance(tree, ast.Module):
                scan_file(tree, rel, raw)

    findings.extend(generated_freshness.scan_placeholders(root, rule_id=RULE_ID))

    declared = _marketplace_name(root)
    if declared is None:
        return findings  # not an app with a contract: nothing to derive from
    anchor = resolve_anchor(root)
    # A malformed marketplace name is one finding on the name itself. The other
    # names are compared with it as declared, so they follow it when it is
    # renamed instead of each failing on the same root cause.
    app = declared
    problem = marketplace_name_problem(declared)
    if problem is not None and anchor is not None:
        findings.append(_marketplace_finding(declared, problem, anchor))

    findings.extend(
        check_app_classes(resolve_leaf_classes(raw), app, directives_by_file)
    )
    findings.extend(check_config(root, app))
    if anchor is not None:
        findings.extend(check_manifests(root, app, anchor))
    return findings


main = make_cli_main(
    scan_all=scan_all,
    discover=discover,
    description=(
        "P074 AppNameNotDerived: every app name an app writes is derived from its "
        "marketplace name (ADR-0026)."
    ),
)

if __name__ == "__main__":
    sys.exit(main())
