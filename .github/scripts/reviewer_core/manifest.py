"""The prompt manifest both reviewers keep of a bundle's requests.

A refused request cannot be logged (no prompts or code leave the run), so a
reviewer records WHERE each piece of its prompt came from instead: enough to
name the suspect files and line ranges of a `provider_rejected` refusal.
"""

from __future__ import annotations

import re
from typing import Any, Protocol, cast

from .bundle import Bundle
from .llm import ContentRejected

# A bundle whose final turn the context ceiling forces before this turn was
# reviewed shallowly (`is_shallow`), and the review is incomplete.
SHALLOW_BEFORE_TURN = 4


def is_shallow(ceiling_turn: int) -> bool:
    """Whether a bundle whose final turn the context ceiling forced at
    `ceiling_turn` (0: it did not) was reviewed shallowly: forced before turn
    `SHALLOW_BEFORE_TURN` (FND-5316: a live bundle hit it at turn 3 of 24, and
    the summary called the review complete)."""
    return 0 < ceiling_turn < SHALLOW_BEFORE_TURN


class BundleRecord(Protocol):
    """What a refusal record reads of a reviewer's `agent.BundleResult`."""

    turns: int
    sources: list[dict[str, Any]]


# `<function path="a.py" lines="3-9">`, `<file path="a.py">`, `File: a.py (… showing 1-200`
_TAGGED = re.compile(r'path="([^"]+)"(?:[^>]*?\blines="(\d+(?:-\d+)?)")?')
_FILE_HEADER = re.compile(r"(?m)^File: (\S+) \(total \d+ lines, showing (\d+-\d+)")
# `a/b.py:12:` (search hits), `DEFINED a/b.py:3-9`, `  a/b.py:40  caller`
# Anchored at a line start: the code text after a search hit must not add paths.
_LOCATED = re.compile(r"(?m)^\s*(?:DEFINED\s+)?([\w./-]+\.\w+):(\d+(?:-\d+)?)\b")
MAX_RANGES_PER_PATH = 40


def prompt_locations(text: str) -> dict[str, list[str]]:
    """The repo paths (and line ranges, where the text gives them) that `text`
    quotes, in order of first appearance. Ranges per path are capped; the count
    of paths is not."""
    out: dict[str, list[str]] = {}

    def add(path: str, lines: str | None) -> None:
        ranges = out.setdefault(path, [])
        if lines and lines not in ranges and len(ranges) < MAX_RANGES_PER_PATH:
            ranges.append(lines)

    for rx in (_TAGGED, _FILE_HEADER, _LOCATED):
        for m in rx.finditer(text):
            add(m.group(1), m.group(2))
    return out


def initial_sources(
    bundle: Bundle, pr_meta: dict[str, Any], ctx: str
) -> list[dict[str, Any]]:
    """The manifest of a bundle's first prompt: the PR description, the context
    block (callers, changed functions, patterns) and each file's diff hunks."""
    background = len(pr_meta.get("title") or "") + len(pr_meta.get("body") or "")
    before_files = ctx.split("<review_files>", 1)[0]
    out: list[dict[str, Any]] = [
        {"after_turn": 0, "kind": "pr_description", "chars": background},
        {
            "after_turn": 0,
            "kind": "context",
            "chars": len(before_files),
            "files": prompt_locations(before_files),
        },
    ]
    for fd in bundle.files:
        out.append(
            {
                "after_turn": 0,
                "kind": "diff",
                "chars": len(bundle.render(fd)),
                "files": {
                    fd.path: [
                        f"{h.new_start}-{h.new_start + max(h.new_len, 1) - 1}"
                        for h in fd.hunks
                    ]
                },
            }
        )
    return out


def refusal_record(e: ContentRejected, res: BundleRecord) -> dict[str, Any]:
    """What the run report says about a refused request. `suspects` is what
    entered the prompt since the last successful turn: on turn 0 the whole
    first prompt, later only the tool results the model had just pulled in."""
    return {
        "stage": e.stage,
        "turn": res.turns,
        "request_chars": e.request_chars,
        "input_tokens_est": e.input_tokens_est,
        "error": e.error,
        "suspects": [s for s in res.sources if s["after_turn"] == res.turns],
        "sent": res.sources,
    }


def suspect_paths(refusal: dict[str, Any]) -> list[str]:
    """The files a refusal's suspects quote, in order, without duplicates."""
    seen: dict[str, None] = {}
    suspects = cast(list[dict[str, Any]], refusal.get("suspects") or [])
    for s in suspects:
        for p in cast(dict[str, list[str]], s.get("files") or {}):
            seen.setdefault(p, None)
    return list(seen)


class BundleStop(Protocol):
    """How a reviewer's `agent.BundleResult` ended."""

    stop: str
    tool_calls: dict[str, int]


def no_answer(res: BundleStop) -> bool:
    """Whether a bundle's loop ended without an answer: on empty turns or a
    forced final turn (a retry's included), with no code_comment call at any
    turn (one with no comments is an answer: "nothing found") and no
    task_done. A failed bundle (budget, error, refusal) is not this: its stop
    already makes the review incomplete."""
    return res.stop in ("empty_turns", "final_round") and not res.tool_calls.get(
        "code_comment"
    )
