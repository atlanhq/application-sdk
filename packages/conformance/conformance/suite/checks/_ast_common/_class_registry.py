"""The cross-file class registry and entrypoint-contract scan the K-series rules share.

K006 (manifest ``$.extract.outputs`` refs), K016 (artifact-schema declarations)
and the filter-string acceptance check all start the same way: parse every
file, build one class registry keyed by bare class name, then find each
entrypoint's Input/Output contract classes.  That logic decides which classes
the rules see (first definition wins on a duplicate name, aliases come from the
class's own file), so it lives here once: a fix lands in every rule that reads
the registry.

Not re-exported from :mod:`conformance.suite.checks._ast_common`: it builds on
``prescriptions`` and ``_entrypoint_contract_classes``, which themselves import
``_ast_common``.  Import it from this submodule.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from pathlib import Path

from conformance.suite.checks._entrypoint_contract_classes import (
    CodeContractScan,
    scan_file_for_entrypoint_contracts,
)
from conformance.suite.checks.prescriptions._decorator_provenance import (
    collect_import_provenance,
)
from conformance.suite.checks.prescriptions._error_code_prefix import (
    ClassRecord,
    collect_classes,
    collect_import_aliases,
)

from ._directives import _IgnoreDirective, _parse_directives
from ._scan_path import relative_uri
from ._source_cache import load_source

__all__ = ["ClassRegistry", "build_class_registry"]


@dataclass(frozen=True)
class ClassRegistry:
    """Every parsed file of a repo, its classes, and its entrypoint contracts.

    All per-file maps are keyed by the repo-relative path, the same string as
    :attr:`ClassRecord.file`, so a class's *own* file's aliases and directives
    can be looked up from its record.
    """

    trees: dict[str, ast.AST] = field(default_factory=dict)
    directives: dict[str, dict[int, _IgnoreDirective]] = field(default_factory=dict)
    aliases: dict[str, dict[str, str]] = field(default_factory=dict)
    #: Bare class name to its record; the first definition met wins.
    by_name: dict[str, ClassRecord] = field(default_factory=dict)
    #: The entrypoints found in code and the contract classes each names.
    code: CodeContractScan = field(default_factory=CodeContractScan)


def build_class_registry(paths: list[Path], root: Path) -> ClassRegistry:
    """Parse *paths* and scan them for entrypoint contracts.

    Pass 1 parses every readable file and builds the cross-file class registry
    with each file's directives and import aliases.  Pass 2 walks each module
    for ``@entrypoint`` methods (or an implicit ``App.run()``) and records the
    contract classes they name.  An unreadable or unparseable file is skipped.
    """
    registry = ClassRegistry()

    for path in paths:
        source = load_source(path)
        if source is None:
            continue
        rel = relative_uri(path, root)
        tree = source.tree
        registry.trees[rel] = tree
        registry.directives[rel] = _parse_directives(source.text)
        aliases = collect_import_aliases(tree) if isinstance(tree, ast.Module) else {}
        registry.aliases[rel] = aliases
        for rec in collect_classes(tree, rel, aliases):
            registry.by_name.setdefault(rec.name, rec)

    app_cache: dict[str, bool | None] = {}
    for rel, tree in registry.trees.items():
        if not isinstance(tree, ast.Module):
            continue
        scan_file_for_entrypoint_contracts(
            tree,
            rel,
            registry.aliases.get(rel, {}),
            collect_import_provenance(tree),
            registry.by_name,
            app_cache,
            registry.code,
        )

    return registry
