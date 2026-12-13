"""The facts verify and recheck put beside a finding, the same in both
reviewers: where its quoted code sits now and on the base branch, who can call
the symbol it is in, which repositories a workflow checks out, and which of the
approach check's concerns are still open. Also the spend ledger's booking.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from .baseline import PRAdditions
from .codec import quote_stored
from .diff import FileDiff, anchor, in_removed_lines, locate_in_text
from .index import Index, Symbol, index_source
from .llm import Ledger
from .rest import RATE_LIMITED
from .tooling import secret_path


class SiteFinding(Protocol):
    """What these read of a finding: its file and its quoted code."""

    path: str
    evidence: str


class BaseCheckout(Protocol):
    """What these read of a reviewer's workspace: the base checkout on disk
    and the PR's changed files."""

    root: Path
    diffs: dict[str, FileDiff]


class HasApproach(Protocol):
    """A PR state's approach check result."""

    approach: dict[str, Any]


def book(ledger: Ledger, spent: Ledger) -> None:
    """Add one run's spend to the PR's ledger."""
    ledger.spent_usd += spent.spent_usd
    ledger.calls += spent.calls
    ledger.input_tokens += spent.input_tokens
    ledger.cached_tokens += spent.cached_tokens
    ledger.output_tokens += spent.output_tokens
    ledger.failed_requests += spent.failed_requests
    for k, v in spent.by_stage.items():
        stage = k.split(":", 1)[0]
        ledger.by_stage[stage] = ledger.by_stage.get(stage, 0.0) + v


def caller_facts(idx: Index, sym: Symbol, added: PRAdditions) -> list[str]:
    """Who can call `sym` by name at the PR head, resolved by scope: a nested
    symbol's callers sit inside its enclosing function, so the facts name that
    function's callers too; a same-name call elsewhere is never listed."""

    def listing(callers: list[Symbol]) -> str:
        return (
            ", ".join(
                f"{c.path}:{c.start} {c.qualname.split(':')[-1]}"
                + (" (added by this PR)" if added.added(c.path, c) else "")
                for c in callers[:8]
            )
            or "none"
        )

    got = idx.scoped_callers(sym)
    dotted = sym.qualname.split(":", 1)[1]
    unrelated = (
        f"; {got.unrelated} same-name call{'s' * (got.unrelated != 1)} elsewhere "
        "unrelated: no import reaches it"
        if got.unrelated
        else ""
    )
    if got.local_to is not None:
        outer = got.local_to.qualname.split(":", 1)[1]
        return [
            f"local symbol: {dotted} is defined inside {outer}, so no code outside "
            f"it can call it by name (callers inside {outer}: "
            f"{listing(got.callers)}{unrelated})",
            *caller_facts(idx, got.local_to, added),
        ]
    untyped = (
        f"; {got.untyped} more .{sym.name}() call{'s' * (got.untyped != 1)} on a "
        "receiver the index cannot type"
        if got.untyped
        else ""
    )
    reach = (
        f"on a receiver typed as {got.owner.name}"
        if got.owner
        else "in its file or importing it"
    )
    return [
        f"callers of {dotted} at the PR head ({len(got.callers)} {reach}"
        f"{unrelated}{untyped}): {listing(got.callers)}"
    ]


# Files GitHub Actions reads steps from: a workflow (top level only) or an action.
_ACTIONS_FILE = re.compile(
    r"^\.github/(?:workflows/[^/]+|actions/(?:.+/)?action)\.ya?ml$"
)


# `repository: owner/name` on a step (checkout's `with:`), optionally quoted. The
# key must open its line: only indentation, a list dash, or code_now's line-number
# prefix may precede it, so a comment (`# repository: o/decoy`) is never a target.
# The charset is GitHub's own, so a name cannot carry a tag, a path or an expression.
_CHECKOUT_TARGET = re.compile(
    r"^(?:[ \t]*\d+ )?[ \t]*(?:-[ \t]+)?repository:[ \t]*"
    r"[\"']?([A-Za-z0-9-]+/[A-Za-z0-9_.-]+?)(?:\.git)?[\"']?[ \t]*(?:#.*)?$",
    re.MULTILINE,
)


MAX_CHECKOUT_TARGETS = 3


def checkout_target_facts(
    path: str, texts: list[str], visibility: Callable[[str], str | None]
) -> list[str]:
    """For a workflow or action file, the GitHub API visibility of each repo a
    step checks out (`repository: owner/name`) in `texts`, at most
    MAX_CHECKOUT_TARGETS of them. Any other file: no facts and no lookup. A
    failed lookup is stated as unknown, never dropped and never fatal; one
    GitHub refused for the rate limit says so, and that a later recheck can
    read it."""
    if not _ACTIONS_FILE.match(path):
        return []
    targets: list[str] = []
    for text in texts:
        for m in _CHECKOUT_TARGET.finditer(text):
            name = m.group(1)
            if name.split("/")[1] not in (".", "..") and name not in targets:
                targets.append(name)
    out: list[str] = []
    for name in targets[:MAX_CHECKOUT_TARGETS]:
        vis = visibility(name)
        if vis == RATE_LIMITED:
            out.append(
                f"checkout target {name}: visibility unknown (the GitHub API rate"
                " limit refused the lookup; a later recheck can read it)"
            )
        elif vis:
            out.append(f"checkout target {name}: visibility {vis} (GitHub API)")
        else:
            out.append(
                f"checkout target {name}: visibility unknown (the GitHub API lookup failed)"
            )
    return out


QUOTE_NOT_STORED = (
    "this finding's quoted code was not stored (the review state outgrew one "
    "comment), so where it sits now is unknown"
)


def quote_gone(f: SiteFinding) -> str:
    """What `<code_now>` says when the quote is not found: gone from the file,
    or never stored, which says nothing about the code."""
    if quote_stored(f):
        return "(the quoted code is not in this file any more)"
    return f"({QUOTE_NOT_STORED}: judge it from its title and body)"


REMOVED_NOTE = (
    "(the quoted code is code this PR removes, and the finding is about that "
    "removal: its absence is not a fix"
)


def removed_site(ws: BaseCheckout, f: SiteFinding) -> int | None:
    """For a finding that quotes code the PR still removes: the PR-head line its
    deletion sits at (0 when the file is deleted whole). None otherwise."""
    fd = ws.diffs.get(f.path)
    if fd is None or not in_removed_lines(fd, f.evidence):
        return None
    span = anchor(fd, f.evidence)
    return span[0] if span else 0


def new_copy_of_removed(ws: BaseCheckout, f: SiteFinding, at: int) -> bool:
    """Whether the head match at `at` is a copy the PR added of code it removes.

    A short quote such as `return x` can survive in a newly added function
    after the original is deleted. That copy is not the quoted code still
    being there, so the removal stays the finding's subject."""
    fd = ws.diffs.get(f.path)
    return (
        bool(at)
        and fd is not None
        and at in fd.added_lines
        and in_removed_lines(fd, f.evidence)
    )


BASE_EXCERPT_LINES = 120  # a longer base symbol is shown as a window, like <code_now>


def at_base_branch(
    ws: BaseCheckout, f: SiteFinding, head_sym: Symbol | None, head_line: int = 0
) -> str:
    """The finding's enclosing function or class as it is on the BASE branch.

    The checkout is the base branch; `ws.text` overlays the PR head, so the
    base copy is read from disk. Verify needs it to tell a break against what
    shipped from one against an intermediate commit of this PR: without it
    the call sees only the PR head and the round's diff. The symbol is found
    at the head (enclosing the finding's line), then looked up in the base
    file by its dotted name, which survives a rename of the file. A finding
    outside any function or class (a module constant) gets the base lines
    around its quoted code instead."""
    fd = ws.diffs.get(f.path)
    rel = (
        fd.old_path if fd and fd.status == "renamed" and fd.old_path else f.path
    ) or ""
    if rel and secret_path(rel):
        # A file renamed from `.env`: the base copy is the secret file itself.
        return f"(the base copy of {rel} is not shown: it may hold secrets)"
    root = ws.root.resolve()
    path = (root / rel).resolve()
    if not rel or root not in path.parents or not path.is_file():
        return f"absent on base: {rel or f.path} (the file does not exist there)"
    try:
        text = path.read_text(encoding="utf-8")
        ast.parse(text)
    except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
        return f"(the base copy of {rel} could not be read or parsed)"
    if head_sym is None:
        # Module level: no symbol to look up, so the quote locates the site.
        at = locate_in_text(text, f.evidence)
        if not at:
            if not quote_stored(f):
                return f"({QUOTE_NOT_STORED})"
            return f"absent on base: the quoted code is not in {rel}"
        return f"{rel}: module level\n{numbered(text, at - 15, at + 15)}"
    dotted = head_sym.qualname.split(":", 1)[1]
    got = base_symbol_excerpt(root, rel, text, f, head_sym, head_line)
    return f"{rel}: {dotted}\n{got}" if got else f"absent on base: {dotted} in {rel}"


def numbered(text: str, lo: int, hi: int) -> str:
    lines = text.splitlines()
    return "\n".join(
        f"{i:>5} {lines[i - 1]}" for i in range(max(lo, 1), min(hi, len(lines)) + 1)
    )


def base_symbol_excerpt(
    root: Path, rel: str, text: str, f: SiteFinding, head_sym: Symbol, head_line: int
) -> str:
    """`head_sym`'s counterpart in `text` (a base copy of `rel`), numbered, or ""
    when the base copy has no symbol of that dotted name.

    The whole symbol when it is under BASE_EXCERPT_LINES, else a window around
    the finding's site: its quote when the base has it, otherwise the same
    offset into the symbol as the finding has into the head symbol. Shared by
    verify (the checkout on disk) and the reviewer's `recheck` (the merge base via the API)."""
    dotted = head_sym.qualname.split(":", 1)[1]
    idx = Index(root=str(root))
    index_source(idx, rel, text)
    base_sym = next(
        (
            idx.symbols[q]
            for q in idx.by_path.get(rel, [])
            if q.split(":", 1)[1] == dotted
        ),
        None,
    )
    if base_sym is None:
        return ""
    lo, hi = base_sym.start, base_sym.end
    if hi - lo >= BASE_EXCERPT_LINES:
        at = locate_in_text(text, f.evidence)
        if not lo <= at <= hi:
            # The quote is PR-only: take the same offset into the base symbol
            # as the finding has into the head symbol, not the symbol's top.
            at = lo + max(head_line - head_sym.start, 0)
        mid = min(at, hi)
        lo, hi = max(mid - 15, lo), min(mid + 15, hi)
    return numbered(text, lo, hi)


CONCERN_ID = re.compile(r"^A\d+$")


def open_concerns(state: HasApproach) -> list[tuple[str, dict[str, Any]]]:
    """The approach check's concerns not yet addressed, with stable ids A1, A2, …
    (the concern list is fixed once per PR, so its order is the id)."""
    ap = state.approach or {}
    if ap.get("verdict") != "concerns":
        return []
    return [
        (f"A{i}", c)
        for i, c in enumerate(ap.get("concerns") or [], 1)
        if c.get("status", "open") == "open"
    ]
