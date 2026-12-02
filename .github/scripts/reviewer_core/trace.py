"""Step-by-step trace of a review run, for the job log.

Every decision a reviewer makes is printed as it happens, one collapsible section
per phase in the Actions log (``::group::``), so a run can be read top to
bottom: why it was admitted, which files and bundles, what the approach check
concluded, every turn and tool call each bundle's agent made, where each
comment landed, what the fact-check removed, what was posted.

Only metadata is printed: paths, counts, ids, statuses, short tool-argument
summaries. Never a prompt, a model's reasoning, source code beyond a one-line
quote, or a credential.

Each reviewer holds one `Trace`, named for it (`lens/identity.py`,
`connector_reviewer/identity.py`), and prints through that: the prefix is the
reviewer's name, never module state.
"""

from __future__ import annotations

import os
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from .typed import objects

_lock = threading.Lock()


def _in_actions() -> bool:
    return os.environ.get("GITHUB_ACTIONS") == "true"


class Trace:
    """The job-log trace of one reviewer, every line prefixed with its name."""

    def __init__(self, name: str) -> None:
        self.name = name

    def line(self, msg: str) -> None:
        with _lock:
            print(f"{self.name}: {msg}", file=sys.stderr, flush=True)

    @contextmanager
    def group(self, title: str) -> Iterator[None]:
        """A collapsible section in the Actions log (a plain header elsewhere)."""
        with _lock:
            print(
                f"::group::{self.name} · {title}"
                if _in_actions()
                else f"── {self.name} · {title}",
                file=sys.stderr,
                flush=True,
            )
        try:
            yield
        finally:
            if _in_actions():
                with _lock:
                    print("::endgroup::", file=sys.stderr, flush=True)

    @staticmethod
    def short(value: Any, limit: int = 120) -> str:
        return short(value, limit)

    @staticmethod
    def args_summary(name: str, args: dict[str, Any]) -> str:
        return args_summary(name, args)


def short(value: Any, limit: int = 120) -> str:
    """A one-line, length-capped rendering of a tool argument or value."""
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def args_summary(name: str, args: dict[str, Any]) -> str:
    """What a tool call asked for, in a few words — never a full payload."""
    if name == "code_comment":
        items: list[Any] = args.get("comments") or []
        sev: dict[Any, int] = {}
        for c in objects(items):
            sev[c.get("severity", "?")] = sev.get(c.get("severity", "?"), 0) + 1
        return f"{len(items)} comment(s) " + ", ".join(
            f"{k}×{v}" for k, v in sev.items()
        )
    if name == "read_file":
        return f"{args.get('file_path')} lines {args.get('start_line') or 1}-{args.get('end_line') or '…'}"
    if name == "search_code":
        glob = f" in {args.get('path_glob')}" if args.get("path_glob") else ""
        return f"{short(args.get('search_text'), 60)!r}{glob}"
    if name == "find_symbol":
        return str(args.get("name"))
    if name == "read_diff":
        return ", ".join(args.get("path_array") or [])[:120]
    if name == "task_done":
        return str(args.get("state"))
    if name == "approach_verdict":
        return (
            f"verdict={args.get('verdict')} concerns={len(args.get('concerns') or [])}"
        )
    return short(args, 80)
