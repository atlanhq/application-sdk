"""What a PR's range holds, read the same way by both reviewers: the kind of
run, the author's own part of an incremental range, the head-side text of the
changed files, renames and deletions, and the PR-head reader the baseline uses.

Each reviewer passes its own `Trace` (`identity.trace`) where a function logs.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from typing import Protocol

from . import baseline
from .baseline import PRAdditions
from .codec import SEVERITIES
from .diff import FileDiff, Hunk, Line
from .tooling import secret_diff
from .trace import Trace


class HeadFiles(Protocol):
    """The GitHub reads these take: a merge base and a file at a ref."""

    def merge_base(self, base: str, head: str) -> str: ...

    def file_at(self, path: str, ref: str) -> str | None: ...


def describe_mode(
    *,
    mode: str,
    reviewed_head: str,
    pending: int,
    force: bool,
    model_changed: bool,
    ancestry: str,
) -> str:
    """The kind of run, in plain words, with the reason for a full re-review."""
    if mode == "retry":
        return f"retry · {pending} file(s) left unreviewed last run"
    if not reviewed_head:
        return "first review"
    if mode == "incremental":
        return f"re-review · only commits since {reviewed_head[:7]}"
    if force:
        why = "requested with force"
    elif model_changed:
        why = "the model changed since the last review"
    elif ancestry and ancestry != "ahead":
        why = "the branch was force-pushed or rebased"
    else:
        why = "the last reviewed commit could not be compared"
    return f"re-review · full, because {why}"


def only_pr_changes(
    incremental: list[FileDiff], pr: list[FileDiff]
) -> tuple[list[FileDiff], list[str], int]:
    """The incremental diff restricted to the PR's own change.

    Both diffs number their RIGHT side against the same PR-head file, so an
    added line in `reviewed_head..head` is the author's only if the PR's
    `base...head` diff adds that line too. A file the PR does not change at
    all was changed only by a merge from the base branch and is dropped; in a
    PR file, a line the merge added becomes plain context; a hunk left with
    no change of the author's is dropped.

    Returns (kept files, dropped paths, count of added lines demoted)."""
    pr_by_path = {fd.path: fd for fd in pr}
    kept: list[FileDiff] = []
    dropped: list[str] = []
    demoted = 0
    for fd in incremental:
        own = pr_by_path.get(fd.path)
        if own is None:
            dropped.append(fd.path)
            continue
        own_added = own.added_lines
        # A removed line is the author's when the PR's own diff removes the same
        # text from this file: old-side numbers differ between the two diffs, so
        # text is the stable key. A deletion only the merge brought in is not.
        own_removed = Counter(
            ln.text for h in own.hunks for ln in h.lines if ln.kind == "-"
        )
        hunks: list[Hunk] = []
        for h in fd.hunks:
            lines: list[Line] = []
            mine = False
            for ln in h.lines:
                if ln.kind == "+" and ln.new_no not in own_added:
                    lines.append(
                        Line(" ", None, ln.new_no, ln.text)
                    )  # the merge added it
                    demoted += 1
                else:
                    lines.append(ln)
                    mine = mine or ln.kind == "+"
                    if ln.kind == "-" and own_removed[ln.text] > 0:
                        own_removed[ln.text] -= 1
                        mine = True  # an author's deletion, even with nothing added
            if mine:
                hunks.append(
                    Hunk(
                        h.old_start, h.old_len, h.new_start, h.new_len, h.header, lines
                    )
                )
        if hunks:
            kept.append(
                FileDiff(
                    path=fd.path,
                    old_path=fd.old_path,
                    status=fd.status,
                    is_binary=fd.is_binary,
                    hunks=hunks,
                )
            )
        elif fd.hunks:
            dropped.append(fd.path)
    return kept, dropped, demoted


def base_merged_in(
    trace: Trace, gh: HeadFiles, base: str, reviewed_head: str, head: str
) -> str:
    """Why `reviewed_head..head` is taken to carry base-branch changes, or ""
    when it carries none.

    The range carries base-branch changes only when a merge brought them in,
    which moves the merge base with the base branch. Without one, every change
    in the range is the author's, including a line restored to what the base
    branch has and a commit that only deletes.

    A merge base that cannot be read (a rate limit, a missing SHA) is not proof
    of a merge: taking it as one could drop an author's restoration from review
    with nothing marking the run incomplete. The whole range is reviewed
    instead; at worst a merged-in base change is reviewed too, which costs a
    little and hides nothing."""
    before = gh.merge_base(base, reviewed_head)
    after = gh.merge_base(base, head)
    if not before or not after:
        trace.line(
            "the merge base could not be read: reviewing the whole range "
            "since the last review, as if no base merge happened"
        )
        return ""
    if before != after:
        return f"the merge base moved from {before[:7]} to {after[:7]}"
    return ""


def author_files_in_range(
    incremental: list[FileDiff], pr: list[FileDiff], finding_paths: set[str]
) -> dict[str, FileDiff]:
    """After a base merge: the whole `reviewed_head..head` diff of every file
    the author may have changed, by path, for verify.

    `only_pr_changes` keeps only lines the PR adds against the base branch, so
    it also sets aside an author's restoration of base lines and an author's
    deletion. Verify must still see those. A file in the range counts when the
    PR changes it or an open finding sits in it; a file the base merge alone
    changed may count too, which costs one verify call, never a missed fix."""
    pr_paths = {fd.path for fd in pr}
    return {
        fd.path: fd
        for fd in incremental
        if fd.hunks and (fd.path in pr_paths or fd.path in finding_paths)
    }


def sev_at_least(sev: str, floor: str) -> bool:
    return (
        SEVERITIES.index(sev) <= SEVERITIES.index(floor)
        if floor in SEVERITIES
        else True
    )


def head_side_text(
    gh: HeadFiles, files: list[FileDiff], head: str, max_files: int
) -> dict[str, str]:
    """The PR-head text of each changed file, "" for a path the PR removes.

    The checkout is the base branch, and this map overlays it (reads, file
    listing, search, the index), so anything missing here reads as the base
    branch's copy. A renamed file's old path is removed by the PR just like a
    deletion. Without it the old file stays visible, and a finding that says
    "this file is still here" can never be verified fixed. Old paths cost no
    request, so every rename in the diff is covered, not only the first
    `max_files` changed files. An old path the PR puts a file back at is never
    marked removed, wherever that file sits in the diff: inside the cap it has
    its head text, and past it it reads as any uncapped file does.

    A change that may hold secrets is never fetched: a file renamed from `.env`
    carries the `.env` content under an ordinary name, and anything in this map
    can reach a prompt through a lookup (read, search, the index).
    """
    head_text: dict[str, str] = {}
    for fd in files[:max_files]:
        if fd.status == "deleted":
            head_text[fd.path] = ""
        elif not fd.is_binary and not secret_diff(fd):
            head_text[fd.path] = gh.file_at(fd.path, head) or ""
    for fd in renamed_away(files):
        head_text[str(fd.old_path)] = ""
    return head_text


def renamed_away(files: list[FileDiff]) -> list[FileDiff]:
    """The renames whose old path no file occupies at the PR head.

    A path the PR puts a file back at (anywhere in the diff) is not removed,
    so it is left out."""
    at_head = {fd.path for fd in files if fd.status != "deleted"}
    return [
        fd
        for fd in files
        if fd.status == "renamed"
        and fd.old_path
        and fd.old_path != fd.path
        and fd.old_path not in at_head
    ]


def secret_origin(files: list[FileDiff], pr: list[FileDiff]) -> list[FileDiff]:
    """`files` (a round's range), where a file the whole PR renamed from a path
    that may hold secrets keeps that rename source.

    In a later round's range such a file reads as an ordinary change of its new
    path, while its content is still the secret file's. Carrying the source over
    lets `secret_diff` refuse it in every prompt, as it does in the PR's diff."""
    origin = {fd.path: fd.old_path for fd in pr if fd.old_path and secret_diff(fd)}
    return [
        FileDiff(
            path=fd.path,
            old_path=origin[fd.path],
            status=fd.status,
            is_binary=fd.is_binary,
            hunks=fd.hunks,
        )
        if fd.path in origin and not secret_diff(fd)
        else fd
        for fd in files
    ]


def removed_paths(files: list[FileDiff]) -> str:
    """Every path the whole PR deletes or renames away, one per line, for the
    verify call.

    Verify sees the site of each finding and this round's diff, never the
    repository, so a finding that says another file "is still present" could
    not be judged at all and stayed open for good. The list is the whole PR's,
    not this round's: a rename made in an earlier round is still in effect. A
    path the PR puts a file back at is not removed and is left out
    (`renamed_away`, the same rule the head-text overlay uses).
    """
    lines = [f"deleted: {fd.path}" for fd in files if fd.status == "deleted"]
    lines += [f"renamed: {fd.old_path} -> {fd.path}" for fd in renamed_away(files)]
    return "\n".join(sorted(lines, key=lambda line: line.split(": ", 1)[1]))


def pr_added(
    trace: Trace,
    gh: HeadFiles,
    base: str,
    head: str,
    full_files: list[FileDiff],
    head_text: dict[str, str],
) -> PRAdditions:
    """`baseline.pr_additions` with the merge-base copies read through the API.

    No merge base, no symbols: it fails closed (added paths still come from the
    PR's diff, which GitHub computes against the merge base)."""
    mb = gh.merge_base(base, head)

    def read_base(path: str) -> str | None:
        return gh.file_at(path, mb) if mb else None

    return baseline.pr_additions(
        full_files, head_reader(trace, gh, head, head_text, full_files), read_base
    )


BASELINE_EXTRA_FILES = 200  # head reads past `max_changed_files`, for the baseline only


def head_reader(
    trace: Trace,
    gh: HeadFiles,
    head: str,
    head_text: dict[str, str],
    full_files: list[FileDiff],
) -> Callable[[str], str | None]:
    """PR-head text for the baseline: the overlay first, then the API.

    The overlay holds only the first `max_changed_files` files, and a Python
    file past it would otherwise drop out of the baseline, so a compatibility
    finding on a symbol it adds could still block. Those files are read here,
    up to BASELINE_EXTRA_FILES; past that the rest fail closed (judged as before)
    and the trace says so."""
    extra = [
        fd.path
        for fd in full_files
        if fd.path.endswith(".py")
        and fd.status in ("modified", "renamed")
        and fd.path not in head_text
        and not secret_diff(fd)
    ]
    allowed = set(extra[:BASELINE_EXTRA_FILES])
    if len(extra) > len(allowed):
        trace.line(
            f"baseline: {len(extra) - len(allowed)} changed Python file(s) past "
            f"{BASELINE_EXTRA_FILES} extra reads were left out (judged as before)"
        )

    def read(path: str) -> str | None:
        if path in head_text:
            return head_text[path] or None
        return gh.file_at(path, head) if path in allowed else None

    return read
