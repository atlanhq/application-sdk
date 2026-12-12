"""The run report's parts both reviewers write the same way: the provider
refusal table, the redacted call log and writing the report out.

Each reviewer's `report.py` builds its own report (connector-reviewer's holds
the skeptic pass and more per bundle) and binds `write` to it.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

from .llm import redact

R = TypeVar("R")


def redacted(event: dict[str, Any]) -> dict[str, Any]:
    """`event` with its `error` text redacted (a copy; the original is kept)."""
    if not event.get("error"):
        return event
    return {**event, "error": redact(str(event["error"]))}


def _where(files: dict[str, list[str]]) -> str:
    return "; ".join(
        f"`{p}`" + (f" {', '.join(r)}" if r else "") for p, r in files.items()
    )


def refusal_lines(bundles: list[dict[str, Any]]) -> list[str]:
    """Each request the model provider refused: its size, the full gateway error,
    and what it held, suspects (new since the last successful turn) first."""
    out: list[str] = []
    for b in bundles:
        r = b.get("refusal")
        if not r:
            continue
        out += [
            f"### Refused by the model provider: {r['stage']}",
            f"Turn {r['turn']} · request {r['request_chars']} chars (~{r['input_tokens_est']} tokens)",
            "",
            f"Gateway error: `{r['error']}`",
            "",
            "| new since last successful turn | source | chars | files and lines |",
            "|---|---|---|---|",
        ]
        for s in r["sent"]:
            what = s["kind"] + (f" {s['tool']}({s['args']})" if s.get("tool") else "")
            new = "**yes**" if s["after_turn"] == r["turn"] else ""
            out.append(
                f"| {new} | {what} | {s['chars']} | {_where(s.get('files') or {})} |"
            )
        out.append("")
    return out


def write(
    build: Callable[[R], dict[str, Any]],
    markdown: Callable[[dict[str, Any], int], str],
    res: R,
    pr: int,
    json_path: str | None,
    summary_path: str | None,
) -> dict[str, Any]:
    """Build the report of `res` and write it: as JSON to `json_path` and as
    Markdown appended to `summary_path` (the job summary), each when given."""
    rep = build(res)
    if json_path:
        Path(json_path).write_text(json.dumps(rep, indent=2, default=str))
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as fh:
            fh.write(markdown(rep, pr))
    return rep
