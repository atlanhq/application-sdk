"""The findings codec both reviewers share: how a finding is normalised, how
the PR state is cut to fit a comment and stored in it, and how a round's
findings are folded into the frozen set.

Each reviewer keeps its own `Finding` and `PRState` dataclasses (connector-
reviewer stores more on both) and its own state marker; the rules that read
and write them are here once. A finding is anything with the fields
`StoredFinding` names; a state is a dict of `asdict(PRState)`.
"""

from __future__ import annotations

import base64
import json
import re
import zlib
from collections.abc import Callable, Mapping
from dataclasses import fields
from typing import Any, Protocol, TypeVar

SEVERITIES = ("critical", "high", "medium", "low")
BLOCKING = ("critical", "high")
CATEGORIES = (
    "bug",
    "security",
    "performance",
    "maintainability",
    "test",
    "style",
    "documentation",
    "other",
)
BODY_KEEP = 600  # characters of an open finding's body kept in the state
EVIDENCE_KEEP_RESOLVED = 160  # the part the fingerprint is built from


class StoredFinding(Protocol):
    """What the codec reads and writes on a finding."""

    id: str
    line: int
    severity: str
    category: str
    evidence: str
    status: str
    round: int

    def fingerprint(self) -> str: ...


F = TypeVar("F", bound=StoredFinding)


def normalise(f: StoredFinding) -> None:
    """A finding as stored: a severity or category outside the known set reads
    as the mildest, and a finding without an id gets its fingerprint."""
    if f.severity not in SEVERITIES:
        f.severity = "low"
    if f.category not in CATEGORIES:
        f.category = "other"
    if not f.id:
        f.id = f.fingerprint()


def leading_lines(text: str, limit: int) -> str:
    """The leading whole lines of `text` that fit in `limit` characters, and
    always the first line: matching is line by line, so a quote cut mid-line
    would stop matching code that is still there."""
    out: list[str] = []
    used = 0
    for line in text.splitlines():
        if out and used + len(line) + 1 > limit:
            break
        out.append(line)
        used += len(line) + 1
    return "\n".join(out)


def quote_stored(f: StoredFinding) -> bool:
    """Whether `f` still has its quoted code. A finding is never made without
    one, so an empty quote is one the state left out (`shrink`'s
    `drop_quotes`): there is nothing to match, which proves nothing about
    whether the code is still there."""
    return bool((f.evidence or "").strip())


def known(cls: type, raw: dict[str, Any]) -> dict[str, Any]:
    """`raw` cut to the fields dataclass `cls` has. A field a newer reviewer
    added (or a revert dropped) must not make every PR's stored state
    unreadable: keep only the fields this version knows."""
    names = {f.name for f in fields(cls)}
    return {k: v for k, v in raw.items() if k in names}


def shrink(
    findings: list[StoredFinding],
    rows: list[dict[str, Any]],
    body_keep: int = BODY_KEEP,
    *,
    evidence_keep: int | None = None,
    drop_resolved: int = 0,
    drop_quotes: int = 0,
    drop_open: int = 0,
    unstored: Mapping[str, Any] | None = None,
    dropped: tuple[str, ...] = (),
) -> list[dict[str, Any]]:
    """The stored rows of `findings` (`rows` is `asdict` of each, in order),
    kept small: a GitHub comment holds at most 65,536 characters. Only what a
    later round reads is stored. An open finding keeps its quoted code (free
    resolution matches it), a capped body (the verify call reads it) and a
    capped suggested change (the summary shows it; there is no inline comment
    holding it). A resolved finding keeps only what the Resolved table shows.
    `unstored` names the fields a later round never reads, with the value each
    is stored as (`scenario` always: `""`); `dropped` the fields left out of
    every row, read back as their default.

    The last resorts, for a state too big for a comment even so: `evidence_keep`
    cuts an open finding's quoted code to its leading whole lines within that many
    characters (a line cut in half would no longer match the code it quotes), and
    `drop_resolved` leaves out that many of the oldest resolved findings. Past
    those, `drop_quotes` stores that many open findings (largest quote first)
    with no quoted code at all: the id and the finding stay, and an empty quote
    is never read as "the code is gone" (see `quote_stored`). `drop_open` leaves
    out that many open findings, lowest severity and newest first."""
    gone: set[int] = set()
    if drop_resolved > 0:
        resolved = [i for i, f in enumerate(findings) if f.status != "open"]
        gone |= set(resolved[:drop_resolved])
    opened = [i for i, f in enumerate(findings) if f.status == "open"]
    if drop_open > 0:
        rank = {s: n for n, s in enumerate(SEVERITIES)}
        least = sorted(
            opened,
            key=lambda i: (
                -rank.get(findings[i].severity, len(SEVERITIES)),
                -findings[i].round,
                -i,
            ),
        )
        gone |= set(least[:drop_open])
    quoteless: set[int] = set()
    if drop_quotes > 0:
        largest = sorted(
            (i for i in opened if i not in gone),
            key=lambda i: -len(findings[i].evidence),
        )
        quoteless = set(largest[:drop_quotes])
    cleared = {"scenario": "", **(unstored or {})}
    out: list[dict[str, Any]] = []
    for i, f in enumerate(rows):
        if i in gone:
            continue
        f.update(cleared)
        for name in dropped:
            f.pop(name, None)
        if f["status"] == "open":
            f["body"] = f["body"][:body_keep]
            f["suggestion"] = f["suggestion"][:body_keep]
            if i in quoteless:
                f["evidence"] = ""
            elif evidence_keep is not None:
                f["evidence"] = leading_lines(f["evidence"], evidence_keep)
        else:
            f["body"] = f["suggestion"] = ""
            f["evidence"] = f["evidence"][:EVIDENCE_KEEP_RESOLVED]
        out.append(f)
    return out


def _state_re(marker: str) -> re.Pattern[str]:
    return re.compile(r"<!--\s*" + re.escape(marker) + r":([A-Za-z0-9+/=]+)\s*-->")


def pack(data: dict[str, Any], marker: str) -> str:
    """`data` as a hidden comment block under `marker`."""
    raw = json.dumps(data, separators=(",", ":")).encode()
    return f"<!-- {marker}:{base64.b64encode(zlib.compress(raw, 9)).decode()} -->"


def unpack(comment_body: str, marker: str) -> dict[str, Any] | None:
    """The data of the LAST `marker` block in `comment_body`, or None.

    The reviewer appends the state block after everything else, so the last
    match is the real one. Text earlier in the comment comes from the model and
    the pull request, and must never be read as state."""
    found = _state_re(marker).findall(comment_body or "")
    if not found:
        return None
    try:
        raw = json.loads(zlib.decompress(base64.b64decode(found[-1])))
    except (ValueError, zlib.error):
        return None
    return raw if isinstance(raw, dict) else None


S = TypeVar("S")


def decode_state(
    state_cls: Callable[..., S],
    finding_cls: Callable[..., StoredFinding],
    comment_body: str,
    marker: str,
) -> S | None:
    """The state stored under `marker` in `comment_body`, or None. Only the
    fields this version knows are kept, on the state and on each finding."""
    raw = unpack(comment_body, marker)
    if raw is None:
        return None
    raw["findings"] = [
        finding_cls(**known(finding_cls, f))  # type: ignore[arg-type]
        for f in raw.get("findings", [])
    ]
    return state_cls(**known(state_cls, raw))  # type: ignore[arg-type]


class HoldsFindings(Protocol[F]):
    findings: list[F]


def merge_new(state: HoldsFindings[F], fresh: list[F], *, round_no: int) -> list[F]:
    """Fold a round's findings into the frozen set and return the ones that are new.

    An id already known keeps its original record (and its status); only its
    location is refreshed. That is the convergence rule's mechanical half —
    a re-worded restatement of an old finding cannot become a new one.
    """
    known_ids = {f.id: f for f in state.findings}
    added: list[F] = []
    for f in fresh:
        if f.id in known_ids:
            old = known_ids[f.id]
            old.line = f.line
            continue
        f.round = round_no
        state.findings.append(f)
        known_ids[f.id] = f
        added.append(f)
    return added
