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
from typing import Any, Protocol

from .diff import FileDiff
from .index import Index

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
