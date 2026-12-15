"""The parts of the review tools both reviewers share.

Each reviewer keeps its own `tools.py`: connector-reviewer's lookups also read
the application-sdk source a connector app pins, lens's do not. What is the
same in both lives here, and so does the shape the shared engine needs of a
reviewer's workspace (`Workspace`) and lookups (`Lookups`).

Which paths may hold secrets is decided once, here, for both: a path that
matches is never selected for review, never read by a tool, and never rendered
into a prompt.
"""

from __future__ import annotations

import fnmatch
import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from .diff import FileDiff
from .index import SKIP_DIRS, Index
from .inert import file_block, inert_attr

SECRET_GLOBS = (
    "*.pem",
    "*.key",
    "*.p12",
    "*.jks",
    "*id_rsa*",
    "*id_ed25519*",
    ".env",
    ".env.*",
    "*/.env",
    "*/.env.*",
    ".npmrc",
    ".pypirc",
    ".netrc",
    "*/.npmrc",
    "*/.pypirc",
    "*/.netrc",
    "*.keytab",
)
SAFE_ENV = (".env.example", ".env.sample", ".env.template")


def secret_diff(fd: FileDiff) -> bool:
    """True when either side of this change may hold secrets. A rename from
    `.env` to an ordinary name still carries the deleted `.env` lines in its
    diff, so the source path counts as much as the destination."""
    return secret_path(fd.path) or (
        fd.old_path is not None and secret_path(fd.old_path)
    )


def secret_path(p: str) -> bool:
    name = p.rsplit("/", 1)[-1]
    if name in SAFE_ENV:
        return False
    return any(fnmatch.fnmatch(p, g) or fnmatch.fnmatch(name, g) for g in SECRET_GLOBS)


def parse_args(raw: str) -> dict[str, Any]:
    """Tool arguments as a dict. A malformed payload is salvaged by taking the
    first JSON object in it (read by the JSON decoder, so a brace inside a
    string is text, not structure);
    anything else is an empty dict and the tool reports the error."""
    try:
        v = json.loads(raw or "{}")
        return v if isinstance(v, dict) else {}
    except json.JSONDecodeError:
        start = (raw or "").find("{")
        if start < 0:
            return {}
        try:
            v, _ = json.JSONDecoder().raw_decode(raw, start)
        except json.JSONDecodeError:
            return {}
        return v if isinstance(v, dict) else {}


class Workspace(Protocol):
    """What the shared engine reads of a reviewer's workspace (`tools.Workspace`):
    the index, the changed files, and file text with the PR head overlaid."""

    diffs: dict[str, FileDiff]
    index: Index

    def text(self, rel: str) -> str | None: ...

    def files(self) -> list[str]: ...


@dataclass(frozen=True)
class Lookups:
    """A reviewer's read-only lookups, as the approach check offers them:
    the tool schemas, and the function that runs one call against a workspace."""

    schemas: list[dict[str, Any]]
    run: Callable[[Any, str, dict[str, Any]], str]


SEARCH_EXTS = {
    ".py",
    ".toml",
    ".yaml",
    ".yml",
    ".md",
    ".pkl",
    ".cfg",
    ".ini",
    ".json",
    ".sh",
    ".txt",
}


def workspace_files(root: Path, head_text: dict[str, str]) -> list[str]:
    """Every searchable file of a workspace: the base checkout under `root`
    (no hidden or skipped directory but `.github`, no symlink) overlaid with
    the PR head, `head_text` (path -> content, "" = deleted)."""
    out: list[str] = []
    for p in root.rglob("*"):
        rel = p.relative_to(root)
        if any(
            part in SKIP_DIRS or (part.startswith(".") and part not in (".github",))
            for part in rel.parts[:-1]
        ):
            continue
        if p.suffix in SEARCH_EXTS and p.is_file() and not p.is_symlink():
            out.append(str(rel))
    out.extend(k for k, v in head_text.items() if v and k not in out)
    return sorted(set(out) - {k for k, v in head_text.items() if not v})


def read_diff(ws: Workspace, path_array: list[str]) -> str:
    """The `read_diff` tool: the diff of up to five other changed files. The
    path and diff come from the PR, so they go through `inert` like the line
    review's own `<file>` blocks: a diff line spelling `</file>` cannot close
    the block and open a forged one in the tool reply."""
    out: list[str] = []
    for p in path_array[:5]:
        fd = ws.diffs.get(p)
        # `ws.diffs` holds every changed file, including ones selection
        # skipped, so the guard is applied here too, to both sides of a rename.
        if secret_path(p) or (fd is not None and secret_diff(fd)):
            out.append(
                f'<file path="{inert_attr(p)}">\nnot available: may hold secrets\n</file>'
            )
            continue
        if fd is None:
            out.append(
                f'<file path="{inert_attr(p)}">\nnot changed in this PR\n</file>'
            )
            continue
        out.append(file_block(p, fd.render(max_lines=200)))
    return "\n".join(out)


def tool_schema(
    name: str, desc: str, props: dict[str, Any], required: list[str]
) -> dict[str, Any]:
    """One function tool's schema, as the gateway takes it."""
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": desc,
            "parameters": {"type": "object", "properties": props, "required": required},
        },
    }


def run_tool(
    find_symbol: Callable[[Any, str], str],
    read_file: Callable[[Any, str, int, int | None], str],
    search_code: Callable[[Any, str, str | None, bool], str],
    ws: Any,
    name: str,
    args: dict[str, Any],
) -> str:
    """Run one lookup call against `ws`. Each reviewer binds its own
    `find_symbol`, `read_file` and `search_code` (`tools.run_tool`)."""
    try:
        if name == "find_symbol":
            return find_symbol(ws, str(args.get("name", "")))
        if name == "read_file":
            return read_file(
                ws,
                str(args.get("file_path", "")),
                args.get("start_line") or 1,
                args.get("end_line"),
            )
        if name == "search_code":
            return search_code(
                ws,
                str(args.get("search_text", "")),
                args.get("path_glob"),
                bool(args.get("case_sensitive", True)),
            )
        if name == "read_diff":
            return read_diff(ws, [str(p) for p in (args.get("path_array") or [])])
    except (TypeError, ValueError) as e:
        return f"ERROR: bad arguments for {name}: {e}"
    return f"ERROR: unknown tool {name!r}."
