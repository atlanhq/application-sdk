"""Which changed files are reviewed at all — decided in code, before any model call.

A file excluded here costs nothing. Generated artefacts, lockfiles, vendored
trees and binaries are never worth a model's attention. Each exclusion carries
a reason so the summary can say what was skipped instead of silently not
looking.

A change made only of deletions is reviewed like any other: removing a guard,
a cleanup, a check or a retry bound is a change, and the removed lines are it.
So is a file deleted outright, except a deleted test file, which stays skipped
(connector-reviewer's regression facts name its lost expectations,
`connector_reviewer/facts.py`). A deleted file too
large to read is skipped and counts as unread source (`review.unread_skips`),
as any file too large to read does (FND-5647).
"""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass

from . import context
from .diff import FileDiff
from .tooling import secret_diff

DEFAULT_EXCLUDE = (
    "uv.lock",
    "*.lock",
    "package-lock.json",
    "pnpm-lock.yaml",
    "CHANGELOG.md",
    "**/generated/**",
    "**/_generated/**",
    "**/*.min.js",
    "**/*.svg",
    "**/*.png",
    "**/*.jpg",
    "**/*.jpeg",
    "**/*.gif",
    "**/*.ico",
    "**/*.webp",
    "**/*.snap",
    "**/snapshots/**",
    ".worktrees/**",
)
# A reviewer adds its own repository's generated files to these (lens:
# `lens.config.DEFAULT_EXCLUDE`); a repo's config.toml adds more on top.


# Past this many changed lines (added + deleted) a file is not line-reviewed.
DEFAULT_MAX_CHANGED_LINES = 1500
# The ceiling `/lens large-files` (`/review large-files`) raises it to, for one run only: such a file is
# reviewed in parts (`bundle._parts`) under the PR's $ cap. Bounded on purpose;
# a file past it stays unread and needs a person.
LARGE_FILES_MAX_CHANGED_LINES = 6000


@dataclass
class Selection:
    reviewed: list[FileDiff]
    skipped: list[tuple[str, str]]  # (path, reason)


def _match(path: str, patterns: tuple[str, ...] | list[str]) -> bool:
    return any(
        fnmatch.fnmatch(path, p) or fnmatch.fnmatch("/" + path, "*/" + p.lstrip("*/"))
        for p in patterns
    )


def excluded(path: str, patterns: tuple[str, ...] | list[str]) -> bool:
    """Whether `path` matches one of the exclude patterns, as `select_files` reads them."""
    return _match(path, patterns)


def model_visible(
    files: list[FileDiff], exclude: tuple[str, ...] | list[str] = DEFAULT_EXCLUDE
) -> list[FileDiff]:
    """The changed files whose diff a prompt may carry: never a change that may
    hold secrets (either side of a rename), whatever `exclude` says, and never
    a file the exclude patterns name.

    Selection already applies both to the line review. Every other prompt that
    shows a diff (the approach check, verify, the base-branch check of a new
    finding) gets its files from a wider list (the whole PR, the round's range)
    and must pass it through here first."""
    return [fd for fd in files if not secret_diff(fd) and not _match(fd.path, exclude)]


def select_files(
    files: list[FileDiff],
    *,
    exclude: tuple[str, ...] | list[str] = DEFAULT_EXCLUDE,
    max_changed_lines_per_file: int = DEFAULT_MAX_CHANGED_LINES,
) -> Selection:
    reviewed: list[FileDiff] = []
    skipped: list[tuple[str, str]] = []
    for fd in files:
        # Nothing left on the RIGHT side: the file is deleted, or emptied.
        gone = fd.status == "deleted" or not fd.commentable_lines
        if fd.is_binary:
            skipped.append((fd.path, "binary"))
        elif not fd.hunks:
            skipped.append((fd.path, "no line changed"))  # a pure rename or mode change
        elif secret_diff(fd):
            # Before any other rule: its diff is never sent to the model. The
            # tools refuse to read such a file, and a review must not hand over
            # in a prompt what a tool call would be refused.
            skipped.append((fd.path, "may hold secrets: not sent to the model"))
        elif _match(fd.path, exclude):
            skipped.append((fd.path, "excluded by pattern"))
        elif gone and context._is_test(fd.path):
            skipped.append((fd.path, "deletion only"))
        elif fd.additions + fd.deletions > max_changed_lines_per_file:
            # A file deleted whole says so: both reasons mark unread source
            # (`review.unread_skips`), and the summary names which it was.
            skipped.append(
                (fd.path, f"deleted, {fd.deletions} lines: too large to line-review")
                if gone
                else (
                    fd.path,
                    f"over {_size_limit(fd, max_changed_lines_per_file)} changed lines",
                )
            )
        else:
            reviewed.append(fd)
    return Selection(reviewed=reviewed, skipped=skipped)


def _size_limit(fd: FileDiff, limit: int) -> int:
    """The limit a file too large to review is named as being over: the
    `large-files` ceiling once it is past that too, so its reason is not
    `LARGE_FILES_REASON` and the summary does not offer an opt-in that would
    skip it again."""
    n = fd.additions + fd.deletions
    return (
        LARGE_FILES_MAX_CHANGED_LINES
        if n > LARGE_FILES_MAX_CHANGED_LINES > limit
        else limit
    )


# Why a changed file the line review skipped for size was skipped, as the run
# says it; `/<reviewer> large-files` reads such a file when it is within reach.
LARGE_FILES_REASON = f"over {DEFAULT_MAX_CHANGED_LINES} changed lines"
DELETED_TOO_LARGE = re.compile(r"deleted, (\d+) lines: too large")


def large_files_can_read(why: str) -> bool:
    """Whether the reviewer's `large-files` opt-in would read a file skipped for
    this reason: one over the default limit and within the opt-in ceiling
    (never one past the bundle cap, nor one already past the ceiling)."""
    if why == LARGE_FILES_REASON:
        return True
    m = DELETED_TOO_LARGE.match(why)
    return bool(m) and int(m.group(1)) <= LARGE_FILES_MAX_CHANGED_LINES
