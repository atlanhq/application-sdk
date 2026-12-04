"""Make PR-derived text unable to open or close a tag the harness emits.

A reviewer's prompt is a set of tagged blocks (`<review_files>`, `<file>`,
`<confirmed_findings>`, ...) that the model reads as structure. Text taken
from the PR (its diff, paths, title, description, earlier findings, code the
context builders quote) sits inside those blocks, so a line holding `</file>`
followed by a `<confirmed_findings>` block could read as harness structure,
such as a list of findings not to repeat. `inert` turns the `<` of each
harness tag in such text into `‹`, so `</file>` reads as `‹/file>`. Every
other `<` (comparisons, generics, HTML a PR edits) is left as it is.

The encoding is exact both ways, so `restore` turns a quote the model copied
from the prompt back into the code it quotes: a `‹` the PR itself holds right
before a tag name is doubled (`‹file` reads as `‹‹file`), so a run of `‹`
before a tag name is odd only where a `<` was.

Both reviewers' main review and recheck use this one helper, each with the
tag set its prompt is built from.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class Tags:
    """A tag set's two patterns: one for `inert`, one for `restore`."""

    marked: re.Pattern[str]  # `‹`* then an optional `<`, `/`, a name
    shown: re.Pattern[str]  # a run of `‹`, `/`, a name: what `inert` writes


def tag_pattern(names: Iterable[str]) -> Tags:
    """The tags in `names`, open or closing, in any case: `<file`, `</File`."""
    alternatives = "|".join(
        sorted((re.escape(n) for n in names), key=len, reverse=True)
    )
    return Tags(
        marked=re.compile(rf"(‹*)(<?)(/?)({alternatives})\b", re.IGNORECASE),
        shown=re.compile(rf"(‹+)(/?)({alternatives})\b", re.IGNORECASE),
    )


# Every tag the line review's prompt holds: the ones `build_context` writes,
# the principles or rules message, the reflect step's, and the ones the
# context and facts builders write. PR text anywhere in that prompt goes
# through this set.
REVIEW_TAGS = frozenset(
    {
        "background",
        "title",
        "description",
        "pr_understanding",
        "released_surface_removals",
        "paths_added_by_this_pr",
        "symbols_added_by_this_pr",
        "confirmed_findings",
        "review_files",
        "file",
        "principles",
        "principle",
        "review_rules",
        "diff",
        "comments",
        "context",
        "changed_functions",
        "function",
        "referenced_code",
        "pattern",
        "regression_facts",
        "history_facts",
        "sdk_source",
        "other_sdk_packages",
    }
)

REVIEW = tag_pattern(REVIEW_TAGS)


def _mark(m: re.Match[str]) -> str:
    guillemets, lt, slash, name = m.groups()
    if not guillemets and not lt:
        return m.group(0)  # a bare word, no delimiter
    return "‹" * (2 * len(guillemets) + (1 if lt else 0)) + slash + name


def _unmark(m: re.Match[str]) -> str:
    run, slash, name = m.groups()
    n = len(run)
    return "‹" * (n // 2) + ("<" if n % 2 else "") + slash + name


def inert(text: str, tags: Tags = REVIEW) -> str:
    """`text` with every `tags` delimiter made literal: `</file>` reads as
    `‹/file>`. Other `<` are untouched. `restore` undoes it exactly."""
    return tags.marked.sub(_mark, text)


def restore(text: str, tags: Tags = REVIEW) -> str:
    """`inert` undone: a quote the model copied from the prompt, as the code
    has it."""
    return tags.shown.sub(_unmark, text)


def inert_attr(text: str, tags: Tags = REVIEW) -> str:
    """`text` for a double-quoted attribute value: `inert`, and a `"` cannot
    end the value (it reads as `'`; `real_path` maps a path back)."""
    return inert(text, tags).replace('"', "'")


def real_path(named: str, paths: Iterable[str]) -> str:
    """The path in `paths` the model meant by `named`, which it may have copied
    from an attribute `inert_attr` rewrote. `named` itself when it is one of
    `paths`, or when it matches no path, or more than one."""
    known = list(paths)
    if named in known:
        return named
    hits = [p for p in known if inert_attr(p) == named or inert(p) == named]
    return hits[0] if len(hits) == 1 else named


def file_block(path: str, rendered: str) -> str:
    """One `<file>` block of the line review: its path and rendered diff, both
    from the PR."""
    return f'<file path="{inert_attr(path)}">\n{inert(rendered)}\n</file>'
