"""Generate the documentation's copies of the gate policy from :mod:`.policy`.

A document holds a generated fragment between two markers::

    <!-- gate-policy:blocking -->`AUTH`, `PERMISSION`<!-- /gate-policy -->

:func:`render` produces each fragment from :func:`.policy.describe` and the
policy sets, and :func:`sync` rewrites every marked span in a document. The
unit test ``tests/unit/preflight/test_policy_docs.py`` fails when a committed
document differs from what :func:`sync` would write. Regenerate with::

    uv run python -m application_sdk.preflight._policy_docs

Prose that cannot carry a marker (the conformance rule docs, generated from the
rule definitions) is pinned by claim tests in the same test module instead.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Callable, Iterable
from pathlib import Path

from application_sdk.errors.categories import FailureCategory
from application_sdk.preflight import policy

#: Repo-relative paths of the documents that carry generated fragments, each
#: with the fragment names it marks, in order. Pinned so that deleting or
#: mistyping one marker pair, which would leave that copy hand-written and
#: free to drift, fails :func:`marker_problems` instead of passing silently.
DOCUMENTS: dict[str, tuple[str, ...]] = {
    "docs/concepts/apps.md": (
        "blocking",
        "never-blocking",
        "retried",
        "deterministic-blocking",
        "retried",
        "table",
        "retried",
        "retried",
        "deprecated-fail-open",
        "removed-in",
        "retried",
        "removed-in",
        "removed-in",
        "warmup-terminal",
    ),
    "docs/concepts/handlers.md": (
        "deterministic-blocking",
        "retried",
        "warmup-terminal",
    ),
    "docs/standards/cross-repo-contracts.md": (
        "deterministic-blocking",
        "retried",
        "retried",
    ),
    "docs/standards/preflight-conformance-spec.md": (
        "deterministic-blocking",
        "retried",
        "retried",
        "warmup-terminal",
        "warmup-terminal",
    ),
}

_OPEN_TOKEN = "<!-- gate-policy:"
_CLOSE_TOKEN = "<!-- /gate-policy -->"

_MARKER = re.compile(
    r"<!-- gate-policy:(?P<name>[a-z-]+) -->(?P<body>.*?)<!-- /gate-policy -->",
    re.DOTALL,
)

_GATE_CELL: dict[policy.GateBehaviour, str] = {
    policy.GateBehaviour.BLOCK: "**block**",
    policy.GateBehaviour.RETRY: "retry (`PreflightNoVerdict`)",
    policy.GateBehaviour.PROCEED: "report `would_block`",
}

_WARMUP_CELL: dict[policy.WarmupBehaviour, str] = {
    policy.WarmupBehaviour.END_WAIT: "ends the wait",
    policy.WarmupBehaviour.KEEP_POLLING: "polled again",
}


def _ordered() -> list[FailureCategory]:
    """Every category, deterministic blocks first, then retried blocks, then the rest.

    The order attribution ranks failed checks in; declaration order within each.
    """

    def rank(category: FailureCategory) -> int:
        if category in policy.DETERMINISTIC_BLOCKING:
            return 0
        return 1 if category in policy.RETRIED else 2

    return sorted(FailureCategory, key=rank)


def _names(categories: Iterable[FailureCategory]) -> str:
    """Backticked category names, in :func:`_ordered` order."""
    wanted = frozenset(categories)
    return ", ".join(f"`{c.value}`" for c in _ordered() if c in wanted)


def _table() -> str:
    rows = [
        "| Category | soft | hard, earlier attempt | hard, final attempt "
        "| raised from `warmup` |",
        "| -- | -- | -- | -- | -- |",
    ]
    described = policy.describe()
    for category in _ordered():
        row = described[category]
        name = f"`{category.value}`"
        if row.deprecated_fail_open:
            name += " ¹"
        rows.append(
            f"| {name} | {_GATE_CELL[row.soft]} "
            f"| {_GATE_CELL[row.hard_earlier_attempt]} "
            f"| {_GATE_CELL[row.hard_final_attempt]} "
            f"| {_WARMUP_CELL[row.warmup_raise]} |"
        )
    rows.append("")
    rows.append(
        "¹ In the pre-3.35 fail-open set: raised from `preflight_check`, it fails "
        "open with a deprecation warning (`deprecated_fail_open`) until "
        f"{policy.DEPRECATED_FAIL_OPEN_REMOVED_IN}, and never blocks after."
    )
    return "\n" + "\n".join(rows) + "\n"


#: Every fragment a marker can name, and how to render it.
FRAGMENTS: dict[str, Callable[[], str]] = {
    "table": _table,
    "blocking": lambda: _names(policy.BLOCKING),
    "deterministic-blocking": lambda: _names(policy.DETERMINISTIC_BLOCKING),
    "retried": lambda: _names(policy.RETRIED),
    "never-blocking": lambda: _names(policy.NEVER_BLOCKING),
    "deprecated-fail-open": lambda: _names(policy.DEPRECATED_FAIL_OPEN),
    "warmup-terminal": lambda: _names(policy.WARMUP_TERMINAL),
    "removed-in": lambda: policy.DEPRECATED_FAIL_OPEN_REMOVED_IN,
}


def render(name: str) -> str:
    """The generated text for the fragment ``name``."""
    try:
        return FRAGMENTS[name]()
    except KeyError:
        raise ValueError(f"unknown gate-policy fragment {name!r}") from None


def sync(text: str) -> str:
    """``text`` with every marked span replaced by its generated fragment."""

    def _replace(match: re.Match[str]) -> str:
        name = match.group("name")
        return f"<!-- gate-policy:{name} -->{render(name)}<!-- /gate-policy -->"

    return _MARKER.sub(_replace, text)


def fragment_names(text: str) -> list[str]:
    """The fragment names marked in ``text``, in order."""
    return [m.group("name") for m in _MARKER.finditer(text)]


def marker_problems(text: str, expected: tuple[str, ...]) -> list[str]:
    """What is wrong with ``text``'s markers, or ``[]`` when they are sound.

    Every opening and closing token must belong to a well-formed pair naming a
    known fragment, and the pairs must name ``expected``, in order. Otherwise a
    copy whose marker was lost would be skipped by :func:`sync` and never
    regenerated.
    """
    problems = []
    names = fragment_names(text)
    if text.count(_OPEN_TOKEN) != len(names):
        problems.append("an opening gate-policy marker is malformed or unclosed")
    if text.count(_CLOSE_TOKEN) != len(names):
        problems.append("a closing gate-policy marker has no opening marker")
    unknown = sorted(set(names) - set(FRAGMENTS))
    if unknown:
        problems.append(f"unknown fragments {unknown}")
    if tuple(names) != expected:
        problems.append(f"marks {names}, expected {list(expected)}")
    return problems


def stale_documents(root: Path) -> list[str]:
    """Paths in :data:`DOCUMENTS` whose markers are unsound or fragments out of date."""
    stale = []
    for relative, expected in DOCUMENTS.items():
        text = (root / relative).read_text(encoding="utf-8")
        problems = marker_problems(text, expected)
        if problems:
            stale.append(f"{relative} ({'; '.join(problems)})")
        elif sync(text) != text:
            stale.append(relative)
    return stale


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Regenerate the gate-policy fragments in the docs."
    )
    parser.add_argument(
        "--check", action="store_true", help="exit 1 if a document is stale"
    )
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="repository root")
    args = parser.parse_args(argv)
    if args.check:
        stale = stale_documents(args.root)
        for relative in stale:
            sys.stderr.write(f"stale gate-policy fragments: {relative}\n")
        return 1 if stale else 0
    failed = False
    for relative, expected in DOCUMENTS.items():
        path = args.root / relative
        text = path.read_text(encoding="utf-8")
        problems = marker_problems(text, expected)
        if problems:
            # Regenerating around a lost marker would hide it; fix it by hand.
            sys.stderr.write(f"{relative}: {'; '.join(problems)}\n")
            failed = True
            continue
        synced = sync(text)
        if synced != text:
            path.write_text(synced, encoding="utf-8")
            sys.stdout.write(f"updated {relative}\n")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
