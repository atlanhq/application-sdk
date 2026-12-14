"""P074 AppNameNotDerived: every app name an app writes is derived from its marketplace name.

ADR-0026 makes ``app``, the marketplace name (``contract/app.pkl``'s ``name``,
or ``atlan.yaml``'s when there is no contract), the one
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


def discover(root: Path) -> list[Path]:
    """Python sources under *root*, tests included (log calls are checked there
    too), plus the contract and generated artifacts the placeholder scan reads.

    The artifacts go through the runner's ``--exclude`` filter with the rest, so
    excluding ``contract/`` turns the placeholder scan off as it did under K009.
    """
    seen = set(discover_with_tests(root))
    return sorted(seen | set(generated_freshness.discover(root)))


def _suggestion(declared: str) -> str:
    canonical = canonical_app_name(declared)
    return f": here '{canonical}'" if canonical else ""


def _marketplace_finding(
    declared: str, problem: str, anchor: ContractAnchor
) -> Finding:
    return anchor.finding(
        discriminator="marketplace-name",
        message=(
            f"The marketplace name '{declared}' is not a valid app name: {problem}. "
            f"It is the one name every other app name is derived from, so it must "
            f"be plain lowercase-hyphenated, with no 'atlan-' prefix and no '-app' "
            f"suffix{_suggestion(declared)}. Set name in "
            f"'{anchor.file}' and regenerate; an existing app renames in one pinned "
            f"switch-over release (ADR-0026 rule 6). See {ADR}. "
            f"{SUPPRESSION_POLICY} Suppress with '{anchor.directive}' above line "
            f"{anchor.line} of '{anchor.file}'."
        ),
    )


def _yaml_name_finding(anchor: ContractAnchor) -> Finding:
    assert anchor.yaml_name is not None
    line, value = anchor.yaml_name
    return anchor.finding(
        discriminator="atlan-yaml-name",
        message=(
            f"atlan.yaml line {line} has name '{value}', but the contract's "
            f"marketplace name is '{anchor.name}'. atlan.yaml is generated from "
            f"the contract, so this one is stale or hand-edited: regenerate it "
            f"(`poe generate`) so the two agree. See {ADR}. {SUPPRESSION_POLICY} "
            f"Suppress with '{anchor.directive}' above line {anchor.line} of "
            f"'{anchor.file}'."
        ),
    )


def _code_files(root: Path, paths: list[Path]) -> set[Path]:
    """The non-test subset of *paths*: where App classes and literals are checked.

    The same walk P025 and O005 used, so moving them under P074 neither widens
    nor narrows what they scan.
    """
    code = {p.resolve() for p in discover_code(root)}
    return {p for p in paths if p.resolve() in code}


def _scan_sources(
    paths: list[Path],
    root: Path,
    raw: list[_RawClassDef],
    directives_by_file: dict[str, dict[int, _IgnoreDirective]],
) -> list[Finding]:
    """Log calls and frozen ``{app_name}`` literals in the Python sources, while
    collecting the App classes into *raw* and each file's directives."""
    findings: list[Finding] = []
    sources = {p.resolve() for p in discover_with_tests(root)}
    code_paths = _code_files(root, paths)
    for path in paths:
        if path.resolve() not in sources:
            continue  # a contract or generated artifact: the placeholder scan's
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
    return findings


def _scan_derived(
    root: Path,
    anchor: ContractAnchor,
    raw: list[_RawClassDef],
    directives_by_file: dict[str, dict[int, _IgnoreDirective]],
) -> list[Finding]:
    """Every name derived from the marketplace name, compared with the table."""
    findings: list[Finding] = []
    # A malformed marketplace name is one finding on the name itself. The other
    # names are compared with it as declared, so they follow it when it is
    # renamed instead of each failing on the same root cause.
    app = anchor.name
    problem = marketplace_name_problem(app)
    if problem is not None:
        findings.append(_marketplace_finding(app, problem, anchor))
    if not app:
        return findings  # declared empty: nothing to derive the rest from
    if anchor.yaml_name is not None and anchor.yaml_name[1] != app:
        findings.append(_yaml_name_finding(anchor))
    findings.extend(
        check_app_classes(resolve_leaf_classes(raw), app, directives_by_file)
    )
    findings.extend(check_config(root, app))
    findings.extend(check_manifests(root, app, anchor))
    return findings


def scan_all(paths: list[Path], root: Path) -> list[Finding]:
    """Run P074 over the repo at *root*; *paths* are what :func:`discover`
    returned, after the runner's ``--exclude``."""
    raw: list[_RawClassDef] = []
    directives_by_file: dict[str, dict[int, _IgnoreDirective]] = {}
    findings = _scan_sources(paths, root, raw, directives_by_file)
    findings.extend(generated_freshness.scan_placeholders(root, paths, rule_id=RULE_ID))
    anchor = resolve_anchor(root)
    if anchor is None:
        return findings  # not an app with a contract: nothing to derive from
    findings.extend(_scan_derived(root, anchor, raw, directives_by_file))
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
