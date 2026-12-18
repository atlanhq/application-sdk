"""
Rewrites v2 application_sdk import paths to their v3 equivalents.

Uses libcst for lossless CST-based transformation so that formatting,
comments, and non-import code are preserved byte-for-byte.

What it handles
---------------
- ``from X import Y``                   → rewrites module + symbol
- ``from X import Y as Z``              → rewrites module + symbol, keeps alias
- ``from X import Y, Z``                → rewrites each symbol; when they
                                          map to different new modules,
                                          emits one import per module, each
                                          with its own TODO, keeping every
                                          name and its comments
- ``from X import *``                   → rewrites module path only
- Imports with ``structural=True``      → adds a ``# TODO(upgrade-v3)``
                                          comment on the preceding line
- A non-structural rename (``BaseHandler`` → ``DefaultHandler``) renames
  every use of the old name in the module too, so the module still binds
  every name it uses. When renaming the uses is not safe (the new name is
  already used, the old name appears in a string such as ``__all__``, it is
  rebound, or the import is not at module scope) the import becomes
  ``import New as Old`` instead.
- Two symbols that rewrite to the same target (``get_client`` and
  ``get_async_client``) collapse to one alias.
- ``import <removed module>`` (``import application_sdk.workflows``,
  ``import application_sdk.handlers.base as hb``) and
  ``from <parent> import <removed module>``
  (``from application_sdk import workflows``) → leaves the import as it is
  and adds a ``# TODO(upgrade-v3)`` naming each removed module and its v3
  replacement. Its uses are attribute accesses (``hb.BaseHandler``) the
  rewriter cannot retarget, so check_migration keeps failing until a human
  rewrites them.
- A module that maps to itself (``application_sdk.interceptors.events``)
  → leaves the import as it is and adds its ``# TODO(upgrade-v3)``.
- Running it again over its own output changes nothing and reports nothing:
  a TODO already above an import is not added twice.
- A file that is not UTF-8 or does not parse is reported (``NOT
  REWRITTEN``) and the run goes on with the rest, then exits 1.

What it does NOT do
-------------------
- Merge Workflow + Activities classes into a single App subclass
- Rewrite method bodies or decorator arguments
- Rewrite a module import (``import X``, ``from <parent> import X``) or
  the attribute accesses through it; it only flags them with a TODO
- Rename uses of a structural rename (``Worker`` → ``create_worker``): the
  call sites need a human, and check_migration fails on the old name until
  one rewrites them

Usage
-----
Rewrite a single file (in-place)::

    python -m tools.migrate_v3.rewrite_imports path/to/connector.py

Dry-run a single file (print to stdout)::

    python -m tools.migrate_v3.rewrite_imports --dry-run path/to/connector.py

Rewrite all Python files in a directory tree::

    python -m tools.migrate_v3.rewrite_imports src/

After running, check remaining structural work::

    python -m tools.migrate_v3.check_migration src/
"""

from __future__ import annotations

import argparse
import re
import sys
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import libcst as cst
import msgspec
from libcst.metadata import GlobalScope, MetadataWrapper, ScopeProvider

from application_sdk.observability.logger_adaptor import get_logger

from . import iter_py_files
from .codemods import _module_to_str
from .import_mapping import (
    DEPRECATED_MODULE_ROOTS,
    DEPRECATED_MODULES,
    MODULE_MAP,
    SYMBOL_MAP,
    RewriteTarget,
)

logger = get_logger(__name__)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _str_to_module(dotted: str) -> cst.Attribute | cst.Name:
    """Build a libcst dotted-name node from a string like ``a.b.c``."""
    parts = dotted.split(".")
    result: cst.Attribute | cst.Name = cst.Name(parts[0])
    for part in parts[1:]:
        result = cst.Attribute(value=result, attr=cst.Name(part))
    return result


def _resolve(old_module: str, old_symbol: str) -> RewriteTarget | None:
    """
    Look up the rewrite target for (module, symbol).

    Checks SYMBOL_MAP first, then falls back to MODULE_MAP (keeping the
    symbol name unchanged).
    """
    target = SYMBOL_MAP.get((old_module, old_symbol))
    if target is not None:
        return target

    fallback = MODULE_MAP.get(old_module)
    if fallback is not None:
        new_module, structural, note = fallback
        return RewriteTarget(
            new_module=new_module,
            new_symbol=None,  # keep original symbol name
            structural=structural,
            note=note,
        )
    return None


def _is_removed_module(dotted: str) -> bool:
    """True when *dotted* is a removed SDK module root or a module under one."""
    return any(
        dotted == root or dotted.startswith(root + ".")
        for root in DEPRECATED_MODULE_ROOTS
    )


def _removed_module_todo(modules: Sequence[str]) -> str:
    """TODO text for an import that binds removed SDK *modules*.

    Names each module's v3 replacement from MODULE_MAP (its own entry, or the
    nearest ancestor's) when there is one.
    """
    described: list[str] = []
    for dotted in modules:
        parts = dotted.split(".")
        replacement = next(
            (
                MODULE_MAP[".".join(parts[:end])][0]
                for end in range(len(parts), 0, -1)
                if ".".join(parts[:end]) in MODULE_MAP
            ),
            None,
        )
        described.append(f"{dotted} (now {replacement})" if replacement else dotted)
    return "removed in v3, import what you use from v3: " + ", ".join(described)


def _todo_comment_text(note: str) -> str:
    """The ``# TODO(upgrade-v3)`` comment for *note*, cut to stay on one line."""
    if len(note) > 120:
        note = note[:117] + "..."
    return f"# TODO(upgrade-v3): {note}"


def _code(node: cst.CSTNode) -> str:
    """The source text libcst emits for *node*."""
    return cst.Module(body=[]).code_for_node(node)


def _is_pure_rename(old_symbol: str, target: RewriteTarget) -> bool:
    """True for a non-structural rewrite that changes the symbol's name."""
    return (
        not target.structural
        and target.new_symbol is not None
        and target.new_symbol != old_symbol
    )


class _Collector(cst.CSTVisitor):
    """Gathers every ``ImportFrom``, ``Name`` value and string literal."""

    def __init__(self) -> None:
        super().__init__()
        self.import_froms: list[cst.ImportFrom] = []
        self.names: set[str] = set()
        self.strings: set[str] = set()

    def visit_ImportFrom(self, node: cst.ImportFrom) -> None:
        self.import_froms.append(node)

    def visit_Name(self, node: cst.Name) -> None:
        self.names.add(node.value)

    def visit_SimpleString(self, node: cst.SimpleString) -> None:
        evaluated = node.evaluated_value
        if isinstance(evaluated, str):
            self.strings.add(evaluated)


def _named_in_any_string(name: str, strings: set[str]) -> bool:
    """True when *name* appears as a whole identifier in any of *strings*.

    Catches a compound string annotation (``"BaseHandler | None"``,
    ``"list[BaseHandler]"``) and ``__all__`` entries alike: libcst cannot
    rename inside a string, so the old name must stay bound.
    """
    pattern = re.compile(rf"(?<![\w.]){re.escape(name)}(?!\w)")
    return any(pattern.search(text) for text in strings)


def _plan_reference_renames(
    module: cst.Module,
) -> tuple[dict[cst.Name, str], set[cst.ImportAlias]]:
    """Find the uses a pure rename can rewrite in place.

    Returns the ``Name`` nodes to rename (old use → new symbol) and the import
    aliases whose uses were all planned, which therefore need no
    ``as Old``. Nodes are matched by identity, so the transformer must visit
    *module* itself, not a copy.

    A rename is planned only when it is safe: the import is at module scope,
    it is the only binding of the old name there, every use is a plain
    ``Name`` (not a string annotation), the old name appears as an identifier
    in no string literal (``__all__``, ``"BaseHandler | None"``), and the new name appears nowhere in the module
    (so no use is captured by another binding).
    """
    collector = _Collector()
    module.visit(collector)

    wrapper = MetadataWrapper(module, unsafe_skip_copy=True)
    scopes = wrapper.resolve(ScopeProvider)

    renames: dict[cst.Name, str] = {}
    planned: set[cst.ImportAlias] = set()
    for node in collector.import_froms:
        if isinstance(node.names, cst.ImportStar):
            continue
        old_module = _module_to_str(node.module)
        if old_module not in DEPRECATED_MODULES:
            continue
        scope = scopes.get(node)
        if not isinstance(scope, GlobalScope):
            continue
        for alias in node.names:
            if alias.asname is not None or not isinstance(alias.name, cst.Name):
                continue
            old_sym = alias.name.value
            target = _resolve(old_module, old_sym)
            if target is None or not _is_pure_rename(old_sym, target):
                continue
            new_sym = target.new_symbol
            assert new_sym is not None  # narrowed by _is_pure_rename
            if new_sym in collector.names or _named_in_any_string(
                old_sym, collector.strings
            ):
                continue
            assignments = list(scope.assignments[old_sym])
            if len(assignments) != 1:
                continue
            uses = [access.node for access in assignments[0].references]
            if not all(isinstance(use, cst.Name) for use in uses):
                continue
            for use in uses:
                assert isinstance(use, cst.Name)  # checked above
                renames[use] = new_sym
            planned.add(alias)
    return renames, planned


# ---------------------------------------------------------------------------
# Transformer
# ---------------------------------------------------------------------------


class V3ImportRewriter(cst.CSTTransformer):
    """
    libcst transformer that rewrites deprecated v2 import paths.

    After calling ``tree.visit(rewriter)``, inspect ``rewriter.changes`` for
    a human-readable log of every rewrite that was applied.
    """

    def __init__(self) -> None:
        super().__init__()
        # Log of (file-local description) for each rewrite applied.
        self.changes: list[str] = []
        # Set by leave_ImportFrom when a TODO comment should be added; read
        # (and cleared) by leave_SimpleStatementLine, which adds it only when
        # it is not already there, so a second run changes nothing.
        self._pending_todo: str | None = None
        # Set by leave_ImportFrom when the import itself is left as it is (a
        # module that maps to itself): the change to report if, and only if,
        # leave_SimpleStatementLine adds the TODO.
        self._pending_todo_change: str | None = None
        # Removed modules the current statement line imports (several
        # imports can share one line: ``import a; import b``). Flagged by
        # leave_SimpleStatementLine with one TODO of their own, added only
        # when it is not already there, so a second run changes nothing.
        self._pending_removed: list[str] = []
        # libcst keeps comments above a module's first statement in
        # Module.header, not that statement's leading_lines.
        self._first_statement: cst.BaseStatement | None = None
        self._header_comments: set[str] = set()
        # Planned by visit_Module: uses of a pure rename to rewrite, and the
        # aliases whose uses are all rewritten (the rest get ``as Old``).
        self._reference_renames: dict[cst.Name, str] = {}
        self._planned_aliases: set[cst.ImportAlias] = set()
        # The updated aliases of the ImportFrom being rewritten whose original
        # is in _planned_aliases (libcst may rebuild the alias nodes).
        self._current_planned: set[cst.ImportAlias] = set()
        # Set by leave_ImportFrom when one import splits into one per target
        # module: the TODO note (or None) of each import after the first, in
        # order. Read (and cleared) by leave_SimpleStatementLine, which puts
        # each split import on a line of its own under its own TODO.
        self._pending_split_notes: list[str | None] | None = None

    # ------------------------------------------------------------------
    # Module / Name visitors — rename the uses of a pure rename
    # ------------------------------------------------------------------

    def visit_Module(self, node: cst.Module) -> None:
        self._reference_renames, self._planned_aliases = _plan_reference_renames(node)
        self._first_statement = node.body[0] if node.body else None
        self._header_comments = {
            line.comment.value for line in node.header if line.comment is not None
        }

    def leave_Name(self, original_node: cst.Name, updated_node: cst.Name) -> cst.Name:
        new_name = self._reference_renames.get(original_node)
        if new_name is None:
            return updated_node
        self.changes.append(
            f"  use of {original_node.value} → {new_name} (renamed in place)"
        )
        return updated_node.with_changes(value=new_name)

    # ------------------------------------------------------------------
    # Import visitor — flags ``import <removed module>``
    # ------------------------------------------------------------------

    def leave_Import(
        self, original_node: cst.Import, updated_node: cst.Import
    ) -> cst.Import:
        removed = [
            name
            for alias in updated_node.names
            if _is_removed_module(name := _module_to_str(alias.name))
        ]
        if removed:
            self._flag_removed_modules(removed)
        return updated_node

    def _flag_removed_modules(self, modules: list[str]) -> None:
        """Queue removed *modules* for the current statement line's TODO."""
        self._pending_removed.extend(modules)

    # ------------------------------------------------------------------
    # ImportFrom visitor
    # ------------------------------------------------------------------

    def leave_ImportFrom(
        self,
        original_node: cst.ImportFrom,
        updated_node: cst.ImportFrom,
    ) -> cst.ImportFrom | cst.FlattenSentinel[cst.ImportFrom]:
        if updated_node.relative:
            return updated_node
        old_module = _module_to_str(updated_node.module)
        if old_module not in DEPRECATED_MODULES:
            # ``from application_sdk import workflows``: the module path is
            # live but a name it imports is a removed submodule.
            if not isinstance(updated_node.names, cst.ImportStar):
                removed = [
                    child
                    for alias in updated_node.names
                    if isinstance(alias.name, cst.Name)
                    and _is_removed_module(child := f"{old_module}.{alias.name.value}")
                ]
                if removed:
                    self._flag_removed_modules(removed)
            return updated_node

        # ── star import ──────────────────────────────────────────────────
        if isinstance(updated_node.names, cst.ImportStar):
            fallback = MODULE_MAP.get(old_module)
            if fallback:
                new_module_str, structural, note = fallback
                if structural and note:
                    self._pending_todo = note
                if new_module_str == old_module:
                    self._pending_todo_change = f"  {old_module} (*) [TODO added]"
                    return updated_node
                self.changes.append(f"  {old_module} → {new_module_str} (*)")
                return updated_node.with_changes(module=_str_to_module(new_module_str))
            return updated_node

        # ── named imports ────────────────────────────────────────────────
        aliases: Sequence[cst.ImportAlias] = updated_node.names
        original_aliases = original_node.names
        assert not isinstance(original_aliases, cst.ImportStar)
        self._current_planned = {
            updated
            for original, updated in zip(original_aliases, aliases, strict=True)
            if original in self._planned_aliases
        }

        # Resolve each symbol to its new (module, target).
        resolved: list[tuple[cst.ImportAlias, str, RewriteTarget]] = []
        for alias in aliases:
            if not isinstance(alias.name, cst.Name):
                # Dotted names inside `from X import a.b` — unusual, skip.
                resolved.append((alias, old_module, RewriteTarget(old_module, None)))
                continue
            old_sym = alias.name.value
            target = _resolve(old_module, old_sym)
            if target is None:
                # Symbol not in the map; at minimum rewrite the module via fallback.
                fb = MODULE_MAP.get(old_module)
                if fb:
                    new_mod, structural, note = fb
                    target = RewriteTarget(new_mod, None, structural, note)
                else:
                    target = RewriteTarget(old_module, None)
            resolved.append((alias, old_module, target))

        # Group by new module so we can decide whether to split.
        by_module: dict[str, list[tuple[cst.ImportAlias, str, RewriteTarget]]] = (
            defaultdict(list)
        )
        for alias, om, target in resolved:
            by_module[target.new_module].append((alias, om, target))

        any_structural = any(t.structural for _, _, t in resolved)

        if len(by_module) == 1:
            # All symbols land in the same new module — single import line.
            new_module_str = next(iter(by_module))
            changes_before = len(self.changes)
            new_aliases = self._build_aliases(
                resolved, parenthesized=updated_node.lpar is not None
            )
            if any_structural:
                notes = [t.note for _, _, t in resolved if t.structural and t.note]
                self._pending_todo = (
                    notes[0] if notes else "manual structural refactoring required"
                )
            rewritten = updated_node.with_changes(
                module=_str_to_module(new_module_str),
                names=new_aliases,
            )
            if _code(rewritten) == _code(updated_node):
                # A module that maps to itself (the interceptors): the import
                # stays as it is; only its TODO, if not yet there, is a change.
                del self.changes[changes_before:]
                symbols = ", ".join(
                    a.name.value for a, _, _ in resolved if isinstance(a.name, cst.Name)
                )
                self._pending_todo_change = (
                    f"  {old_module} import of {symbols} [structural, TODO added]"
                )
                return updated_node
            self._log_changes(old_module, new_module_str, resolved)
            return rewritten

        # Multiple target modules: one import per module, in the order each
        # module first appears, so every name stays bound. Each keeps the
        # original's parentheses and its aliases' comments;
        # leave_SimpleStatementLine puts each on its own line with its TODO.
        imports: list[cst.ImportFrom] = []
        notes: list[str | None] = []
        for new_module_str, group in by_module.items():
            group_notes = [t.note for _, _, t in group if t.structural and t.note]
            if group_notes:
                notes.append(group_notes[0])
            elif any(t.structural for _, _, t in group):
                notes.append("manual structural refactoring required")
            else:
                notes.append(None)
            imports.append(
                updated_node.with_changes(
                    module=_str_to_module(new_module_str),
                    names=self._build_aliases(
                        group, parenthesized=updated_node.lpar is not None
                    ),
                    semicolon=cst.MaybeSentinel.DEFAULT,
                )
            )
            self._log_changes(old_module, new_module_str, group)
        self._pending_todo = notes[0]
        self._pending_split_notes = notes[1:]
        return cst.FlattenSentinel(imports)

    # ------------------------------------------------------------------
    # SimpleStatementLine visitor — attaches TODO comments
    # ------------------------------------------------------------------

    def leave_SimpleStatementLine(
        self,
        original_node: cst.SimpleStatementLine,
        updated_node: cst.SimpleStatementLine,
    ) -> cst.SimpleStatementLine | cst.FlattenSentinel[cst.SimpleStatementLine]:
        todo, self._pending_todo = self._pending_todo, None
        todo_change, self._pending_todo_change = self._pending_todo_change, None
        removed, self._pending_removed = self._pending_removed, []
        split_notes, self._pending_split_notes = self._pending_split_notes, None
        # A split import that shares its line with other statements
        # (``from x import a, b; f()``) stays on that line, joined by ``;``:
        # every one of its TODO notes goes above the line.
        own_line_split = split_notes is not None and len(original_node.body) == 1
        notes = [todo] if todo is not None else []
        if split_notes is not None and not own_line_split:
            notes += [note for note in split_notes if note is not None]
        new_comments: list[cst.EmptyLine] = []
        for note in dict.fromkeys(notes):
            comment_text = _todo_comment_text(note)
            if not self._has_comment(original_node, updated_node, comment_text):
                new_comments.append(
                    cst.EmptyLine(indent=True, comment=cst.Comment(comment_text))
                )
                if todo_change is not None:
                    self.changes.append(todo_change)
        if removed:
            # Kept whole: the module names are its content. The import itself
            # is left as it is, so a second run sees it again: add it once.
            comment_text = f"# TODO(upgrade-v3): {_removed_module_todo(removed)}"
            if not self._has_comment(original_node, updated_node, comment_text):
                new_comments.append(
                    cst.EmptyLine(indent=True, comment=cst.Comment(comment_text))
                )
                self.changes.append(
                    f"  {', '.join(removed)} [removed module, TODO added]"
                )
        # Append after any existing leading blank lines so the comment sits
        # immediately above the import.
        new_leading = list(updated_node.leading_lines) + new_comments
        if own_line_split:
            assert split_notes is not None  # narrowed by own_line_split
            return self._split_lines(updated_node, new_leading, split_notes)
        if not new_comments:
            return updated_node
        return updated_node.with_changes(leading_lines=new_leading)

    def leave_SimpleStatementSuite(
        self,
        original_node: cst.SimpleStatementSuite,
        updated_node: cst.SimpleStatementSuite,
    ) -> cst.BaseSuite:
        """Give a one-line suite (``def f(): from x import a``) its TODOs.

        A TODO comment cannot sit inside a one-line suite, so a suite whose
        imports queued one becomes an indented block, handled as a statement
        line. Without this the queued TODO would land above whichever
        statement line is visited next.
        """
        if (
            self._pending_todo is None
            and self._pending_todo_change is None
            and not self._pending_removed
            and self._pending_split_notes is None
        ):
            return updated_node
        lines = self.leave_SimpleStatementLine(
            cst.SimpleStatementLine(body=original_node.body),
            cst.SimpleStatementLine(body=updated_node.body),
        )
        body = list(lines.nodes) if isinstance(lines, cst.FlattenSentinel) else [lines]
        return cst.IndentedBlock(body=body, header=updated_node.trailing_whitespace)

    @staticmethod
    def _split_lines(
        line: cst.SimpleStatementLine,
        first_leading: list[cst.EmptyLine],
        later_notes: list[str | None],
    ) -> cst.FlattenSentinel[cst.SimpleStatementLine]:
        """One line per import of a split *line*, each under its own TODO.

        The first line keeps *line*'s leading lines (*first_leading*); every
        line keeps its trailing comment, so a pragma such as ``# noqa`` still
        applies to each import.
        """
        statements = list(line.body)
        assert len(statements) == len(later_notes) + 1  # one per target module
        lines = [line.with_changes(body=[statements[0]], leading_lines=first_leading)]
        for statement, note in zip(statements[1:], later_notes, strict=True):
            leading = (
                [
                    cst.EmptyLine(
                        indent=True, comment=cst.Comment(_todo_comment_text(note))
                    )
                ]
                if note is not None
                else []
            )
            lines.append(line.with_changes(body=[statement], leading_lines=leading))
        return cst.FlattenSentinel(lines)

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _has_comment(
        self,
        original_node: cst.SimpleStatementLine,
        updated_node: cst.SimpleStatementLine,
        comment_text: str,
    ) -> bool:
        """True when *comment_text* already sits above the statement line."""
        if (
            original_node is self._first_statement
            and comment_text in self._header_comments
        ):
            return True
        return any(
            line.comment is not None and line.comment.value == comment_text
            for line in updated_node.leading_lines
        )

    def _build_aliases(
        self,
        group: list[tuple[cst.ImportAlias, str, RewriteTarget]],
        *,
        parenthesized: bool,
    ) -> list[cst.ImportAlias]:
        """Rebuild the ImportAlias list with updated symbol names.

        A pure rename whose uses were not renamed in place keeps the old name
        bound with ``import New as Old``. Aliases that end up binding the same
        name to the same symbol are dropped after the first. The last alias
        keeps its trailing comma only in a *parenthesized* import where the
        comma ends a line, so a comment after it (``B,  # keep me``) stays.
        """
        new_aliases: list[cst.ImportAlias] = []
        seen: set[tuple[str, str | None]] = set()
        for alias, _old_module, target in group:
            if not isinstance(alias.name, cst.Name):
                new_aliases.append(alias)
                continue
            old_sym = alias.name.value
            new_sym = target.new_symbol if target.new_symbol is not None else old_sym

            asname = alias.asname
            if (
                asname is None
                and _is_pure_rename(old_sym, target)
                and alias not in self._current_planned
            ):
                asname = cst.AsName(name=cst.Name(old_sym))

            bound = (
                asname.name.value
                if asname is not None and isinstance(asname.name, cst.Name)
                else None
            )
            key = (new_sym, bound)
            if key in seen:
                self.changes.append(
                    f"  dropped duplicate import of {new_sym} (from {old_sym})"
                )
                continue
            seen.add(key)
            new_aliases.append(
                alias.with_changes(name=cst.Name(new_sym), asname=asname)
            )

        # Preserve comma/whitespace from the original; strip the trailing comma
        # on the last alias (it may have been dropped as a duplicate, or split
        # into another import) unless it ends a line inside parentheses.
        if new_aliases:
            comma = new_aliases[-1].comma
            keeps_line = (
                parenthesized
                and isinstance(comma, cst.Comma)
                and isinstance(comma.whitespace_after, cst.ParenthesizedWhitespace)
            )
            if keeps_line:
                assert isinstance(comma, cst.Comma)  # narrowed by keeps_line
                assert isinstance(comma.whitespace_after, cst.ParenthesizedWhitespace)
                # The comma may have ended a line inside the group; its
                # last_line then indents the next alias, not the ``)``.
                new_aliases[-1] = new_aliases[-1].with_changes(
                    comma=comma.with_changes(
                        whitespace_after=comma.whitespace_after.with_changes(
                            last_line=cst.SimpleWhitespace("")
                        )
                    )
                )
            else:
                new_aliases[-1] = new_aliases[-1].with_changes(
                    comma=cst.MaybeSentinel.DEFAULT
                )
        return new_aliases

    def _log_changes(
        self,
        old_module: str,
        new_module: str,
        group: list[tuple[cst.ImportAlias, str, RewriteTarget]],
    ) -> None:
        for alias, _, target in group:
            old_sym = alias.name.value if isinstance(alias.name, cst.Name) else "?"
            new_sym = target.new_symbol if target.new_symbol is not None else old_sym
            tag = " [structural]" if target.structural else ""
            self.changes.append(
                f"  {old_module}.{old_sym} → {new_module}.{new_sym}{tag}"
            )


# ---------------------------------------------------------------------------
# File-level helpers
# ---------------------------------------------------------------------------


class UnrewritableFileError(Exception):
    """A file the rewriter cannot read, decode as UTF-8, or parse as Python."""

    def __init__(self, path: Path, reason: str) -> None:
        super().__init__(f"{path}: {reason}")
        self.path = path
        self.reason = reason


@dataclass
class RewriteReport:
    """What a directory rewrite changed, and the files it could not rewrite."""

    # path → change descriptions, for each file the run changed.
    changes: dict[Path, list[str]] = field(default_factory=dict)
    # path → why it was not rewritten. Any entry fails the CLI run: the file
    # may hold v2 imports the run did not touch.
    failures: dict[Path, str] = field(default_factory=dict)


def _parse_file(path: Path) -> cst.Module:
    """Read and parse *path*, or raise UnrewritableFileError."""
    try:
        source = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise UnrewritableFileError(path, f"not valid UTF-8 ({exc.reason})") from exc
    except OSError as exc:
        raise UnrewritableFileError(path, f"cannot be read ({exc.strerror})") from exc
    try:
        return cst.parse_module(source)
    except cst.ParserSyntaxError as exc:
        raise UnrewritableFileError(
            path, f"does not parse (line {exc.raw_line}, column {exc.raw_column})"
        ) from exc


def _rewrite_each(
    paths: Sequence[Path], rewrite_one: Callable[[Path], list[str]]
) -> RewriteReport:
    """Run *rewrite_one* over *paths*, going on past a file it cannot rewrite."""
    report = RewriteReport()
    for p in paths:
        try:
            changes = rewrite_one(p)
        except UnrewritableFileError as exc:
            report.failures[p] = exc.reason
            continue
        if changes:
            report.changes[p] = changes
    return report


def rewrite_file(path: Path, *, dry_run: bool = False) -> list[str]:
    """
    Rewrite all deprecated v2 imports in *path*.

    Returns a list of human-readable change descriptions. The file is
    modified in-place unless *dry_run* is True (in which case the result is
    printed to stdout). Raises UnrewritableFileError when *path* is not
    UTF-8 or does not parse.
    """
    tree = _parse_file(path)

    rewriter = V3ImportRewriter()
    new_tree = tree.visit(rewriter)

    if not rewriter.changes:
        return []

    new_source = new_tree.code
    if dry_run:
        # conformance: ignore[L005] --dry-run emits transformed source to stdout as the tool's data output for piping/redirect; must not be wrapped in a logger
        print(new_source)
    else:
        path.write_text(new_source, encoding="utf-8")

    return rewriter.changes


def rewrite_path(target: Path, *, dry_run: bool = False) -> RewriteReport:
    """
    Rewrite all Python files under *target* (file or directory).

    A file that is not UTF-8 or does not parse is recorded in the report's
    ``failures`` and the run goes on with the rest.
    """
    return _rewrite_each(
        iter_py_files(target), lambda p: rewrite_file(p, dry_run=dry_run)
    )


# ---------------------------------------------------------------------------
# Internal import rewriter (post-directory-consolidation)
# ---------------------------------------------------------------------------


class InternalImportRewriter(cst.CSTTransformer):
    """
    libcst transformer that rewrites connector-internal module paths.

    Used after directory consolidation (Phase 2c) to fix broken imports in
    test files that still reference old paths like ``app.activities.foo``.
    Only the module path is rewritten; symbol names are preserved unchanged.
    """

    def __init__(self, mapping: dict[str, str]) -> None:
        super().__init__()
        self.mapping = mapping
        self.changes: list[str] = []

    def leave_ImportFrom(
        self,
        original_node: cst.ImportFrom,
        updated_node: cst.ImportFrom,
    ) -> cst.ImportFrom:
        old_module = _module_to_str(updated_node.module)
        if old_module not in self.mapping:
            return updated_node
        new_module_str = self.mapping[old_module]
        self.changes.append(f"  {old_module} → {new_module_str}")
        return updated_node.with_changes(module=_str_to_module(new_module_str))


def rewrite_internal_file(
    path: Path,
    mapping: dict[str, str],
    *,
    dry_run: bool = False,
) -> list[str]:
    """
    Rewrite internal module paths in *path* according to *mapping*.

    Returns a list of human-readable change descriptions. The file is
    modified in-place unless *dry_run* is True. Raises UnrewritableFileError
    when *path* is not UTF-8 or does not parse.
    """
    tree = _parse_file(path)

    rewriter = InternalImportRewriter(mapping)
    new_tree = tree.visit(rewriter)

    if not rewriter.changes:
        return []

    new_source = new_tree.code
    if dry_run:
        # conformance: ignore[L005] --dry-run emits transformed source to stdout as the tool's data output for piping/redirect; must not be wrapped in a logger
        print(new_source)
    else:
        path.write_text(new_source, encoding="utf-8")

    return rewriter.changes


def rewrite_internal_imports(
    target_dir: Path,
    mapping: dict[str, str],
    *,
    dry_run: bool = False,
) -> RewriteReport:
    """
    Rewrite connector-internal module paths in all Python files under *target_dir*.

    Used after directory consolidation (Phase 2c) to fix imports that still
    reference old paths (e.g. ``app.activities.foo`` → ``app.foo``).

    Only rewrites the module path in ``from X import Y`` statements; symbol
    names are NOT changed. A file that is not UTF-8 or does not parse is
    recorded in the report's ``failures`` and the run goes on with the rest.
    """
    return _rewrite_each(
        iter_py_files(target_dir),
        lambda p: rewrite_internal_file(p, mapping, dry_run=dry_run),
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Rewrite v2 application_sdk import paths to v3. "
            "Modifies files in-place (use --dry-run to preview)."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "targets",
        nargs="+",
        metavar="PATH",
        help="Python file or directory to rewrite.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the rewritten source to stdout instead of writing files.",
    )
    parser.add_argument(
        "--internal-map",
        metavar="JSON",
        help=(
            "JSON object mapping old internal module paths to new paths. "
            "Rewrites connector-internal imports after directory consolidation "
            "(Phase 2c). Only the module path is rewritten; symbol names are "
            'preserved. Example: \'{"app.activities.foo": "app.foo"}\''
        ),
    )
    return parser


def _log_report(report: RewriteReport, *, dry_run: bool) -> None:
    """Log each changed file (unless *dry_run*) and each file not rewritten."""
    if not dry_run:
        for path, changes in report.changes.items():
            # conformance: ignore[L006] CLI rewrite report; loop is bounded to the actual files/lines this run changed, not an unbounded hot path
            logger.info("REWROTE  %s", path)
            for line in changes:
                # conformance: ignore[L006] CLI rewrite report; loop is bounded to the actual lines changed in this file, not an unbounded hot path
                logger.info("%s", line)
    for path, reason in report.failures.items():
        # conformance: ignore[L006] CLI rewrite report; loop is bounded to the files this run could not rewrite, not an unbounded hot path
        logger.error("NOT REWRITTEN  %s: %s", path, reason)


def main(argv: list[str] | None = None) -> int:
    """Run the CLI. Exit 1 when a path is missing or a file was not rewritten."""
    args = _build_parser().parse_args(argv)

    mapping: dict[str, str] | None = None
    if args.internal_map is not None:
        try:
            mapping = msgspec.json.decode(args.internal_map)
        except ValueError as exc:
            logger.error("--internal-map is not valid JSON: %s", exc, exc_info=True)
            return 2

    total = RewriteReport()
    for raw in args.targets:
        target = Path(raw)
        if not target.exists():
            logger.error("Path does not exist: %s", target)
            return 1
        report = (
            rewrite_path(target, dry_run=args.dry_run)
            if mapping is None
            else rewrite_internal_imports(target, mapping, dry_run=args.dry_run)
        )
        _log_report(report, dry_run=args.dry_run)
        total.changes.update(report.changes)
        total.failures.update(report.failures)

    total_changes = sum(len(changes) for changes in total.changes.values())
    if not args.dry_run:
        logger.info(
            "Done. Rewrote %d file(s), %d import(s).",
            len(total.changes),
            total_changes,
        )
        if total_changes and mapping is None:
            logger.info(
                "Next step: run the migration checker to see remaining structural "
                "work:\n  python -m tools.migrate_v3.check_migration <path>"
            )
    if total.failures:
        logger.error(
            "%d file(s) were not rewritten and may still hold v2 imports; "
            "fix them and run again.",
            len(total.failures),
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
