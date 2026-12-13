"""P067 TempDirOutsideRunScratch — a scratch path from ``tempfile``'s system temp dir.

``tempfile.gettempdir()`` (and ``mkdtemp`` / ``mkstemp`` with no ``dir=``) put
a run's files in the system temp dir.  In workflow code the sandbox refuses
``tempfile`` outright; anywhere, ``cleanup_files`` never removes what lands
there, so it stays on the worker's disk after the run; and a ``/tmp/...``
path has no object-store mapping.  ``App.run_scratch_dir`` is the per-run
directory the SDK owns and removes.

The detector flags, resolving each name in the call's own scope (a parameter
or local that shadows the import is not ``tempfile``):

* every call to ``tempfile.gettempdir`` / ``gettempdirb``;
* a call to ``tempfile.mkdtemp`` / ``mkstemp`` that passes no directory —
  neither ``dir=`` nor a third positional argument — or passes ``None`` for
  it, which means the same system temp dir.

A call that splats ``*args`` or ``**kwargs`` is not flagged, since the
directory may be among them.  ``TemporaryDirectory`` / ``NamedTemporaryFile``
are not matched: they remove themselves.
"""

from __future__ import annotations

import ast

from conformance.suite.checks._ast_common import (
    ModuleMembers,
    _IgnoreDirective,
    make_finding,
    scoped_calls,
)
from conformance.suite.schema.findings import Finding

RULE_ID = "P067"

#: Calls that always name the system temp dir.
_GETTEMPDIR: frozenset[str] = frozenset({"gettempdir", "gettempdirb"})

#: Calls that make a path in the system temp dir unless given a directory;
#: both take it as ``dir=`` or as their third positional argument.
_MAKERS: frozenset[str] = frozenset({"mkdtemp", "mkstemp"})
_DIR_POSITION = 2

#: Calls to either set, resolved in the call's own scope.
_TARGETS = ModuleMembers("tempfile", _GETTEMPDIR | _MAKERS)

_MESSAGE = (
    "`{name}(...)` puts run files in the system temp dir: the workflow sandbox "
    "refuses `tempfile` in workflow code, `cleanup_files` never removes the "
    "directory, and a /tmp path has no object-store mapping. Use the App's "
    "`self.run_scratch_dir` (the same path in `run()` and in every task of the "
    "run, removed when the run ends){maker_hint}; outside an App method, take "
    "the directory as a parameter."
)
_MAKER_HINT = ", or pass `dir=self.run_scratch_dir`"


def _is_none(node: ast.expr) -> bool:
    return isinstance(node, ast.Constant) and node.value is None


def _names_a_dir(call: ast.Call) -> bool:
    """True if *call* passes a directory other than ``None``, or may via a splat."""
    if any(isinstance(arg, ast.Starred) for arg in call.args):
        return True
    for kw in call.keywords:
        if kw.arg is None:
            return True
        if kw.arg == "dir":
            return not _is_none(kw.value)
    if len(call.args) > _DIR_POSITION:
        return not _is_none(call.args[_DIR_POSITION])
    return False


def check_p067(
    tree: ast.AST, filename: str, directives: dict[int, _IgnoreDirective]
) -> list[Finding]:
    """Flag scratch paths taken from ``tempfile``'s system temp dir."""
    findings: list[Finding] = []
    for node, name in scoped_calls(tree, _TARGETS.classify_import, _TARGETS.match):
        is_maker = name.split(".", 1)[1] in _MAKERS
        if is_maker and _names_a_dir(node):
            continue
        findings.append(
            make_finding(
                filename=filename,
                rule_id=RULE_ID,
                node=node,
                message=_MESSAGE.format(
                    name=name, maker_hint=_MAKER_HINT if is_maker else ""
                ),
                directives=directives,
            )
        )
    return findings
