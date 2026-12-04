"""Make PR-derived text unable to open or close a tag the harness emits.

A reviewer's prompt is a set of tagged blocks (`<review_files>`, `<file>`,
`<confirmed_findings>`, ...) that the model reads as structure. Text taken
from the PR (its diff, paths, title, description, earlier findings) sits
inside those blocks, so a line holding `</file>` followed by a
`<confirmed_findings>` block could read as harness structure, such as a list
of findings not to repeat. `inert` turns the `<` of each harness tag in such
text into `‹`, so `</file>` reads as `‹/file>`. Every other `<` (comparisons,
generics, HTML a PR edits) is left as it is.

Both reviewers' main review and recheck use this one helper, each with the
tag set its prompt is built from.
"""

from __future__ import annotations

import re
from collections.abc import Iterable


def tag_pattern(names: Iterable[str]) -> re.Pattern[str]:
    """A pattern matching the opening delimiter of each tag in `names`, open or
    closing, in any case: `<file`, `</File`."""
    alternatives = "|".join(
        sorted((re.escape(n) for n in names), key=len, reverse=True)
    )
    return re.compile(rf"<(/?)({alternatives})\b", re.IGNORECASE)


# The tags the line review's own builder writes (`build_context`, the
# principles or rules message, the reflect step). Blocks other builders hand it
# (the <context> block, the facts blocks) are passed through this set, which
# none of them emits, so code quoted in them cannot end a block or forge one.
OUTER_TAGS = frozenset(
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
    }
)

# Every tag the line review's prompt holds, the other builders' included. Text
# taken straight from the PR (a file's diff, a path, the title, the
# description, an earlier finding) is passed through this set.
REVIEW_TAGS = OUTER_TAGS | {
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

OUTER = tag_pattern(OUTER_TAGS)
REVIEW = tag_pattern(REVIEW_TAGS)


def inert(text: str, tags: re.Pattern[str] = REVIEW) -> str:
    """`text` with every `tags` delimiter made literal: `</file>` reads as
    `‹/file>`. Other `<` are untouched."""
    return tags.sub(lambda m: f"‹{m.group(1)}{m.group(2)}", text)


def inert_attr(text: str, tags: re.Pattern[str] = REVIEW) -> str:
    """`text` for a double-quoted attribute value: `inert`, and a `"` cannot
    end the value."""
    return inert(text, tags).replace('"', "'")


def file_block(path: str, rendered: str) -> str:
    """One `<file>` block of the line review: its path and rendered diff, both
    from the PR."""
    return f'<file path="{inert_attr(path)}">\n{inert(rendered)}\n</file>'
