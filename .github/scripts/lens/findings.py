"""Findings, their stable identity, and the per-PR state that carries across rounds.

A finding's fingerprint is `sha1(category, path, normalised evidence line)` —
not its line number, which moves with every push, and not its prose, which a
model rewrites every time it is asked. Two rounds that see the same defect
therefore agree on its id, which is what lets round 2 ask "is F-3a91 fixed?"
instead of "review this again" — the question that never converges.

State rides in a hidden marker inside lens's own sticky PR comment. Nothing
else stores it, so there is no database to drift from what the PR shows.
"""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field
from typing import Any

from reviewer_core.codec import (  # noqa: F401 - re-exported
    BLOCKING,
    BODY_KEEP,
    CATEGORIES,
    EVIDENCE_KEEP_RESOLVED,
    SEVERITIES,
    decode_state,
    merge_new,
    normalise,
    pack,
    quote_stored,
    shrink,
)

STATE_MARKER = "lens-state"


@dataclass
class Finding:
    path: str
    line: int  # RIGHT-side start, computed from `evidence`; 0 = not placeable inline
    severity: str
    category: str
    title: str
    body: str
    evidence: str  # verbatim code the finding is about ("existing_code")
    end_line: int = 0
    head_line: int = (
        0  # where the quote sits in the PR-head file, when not inline-commentable
    )
    scope: str = "changed"  # changed | unchanged (an incomplete-fix suggestion on unchanged code)
    scenario: str = ""
    suggestion: str = ""
    rule_id: str = ""
    origin: str = "llm"  # llm | gate
    # The reviewer's claim that the harm lands on something that existed before
    # this PR (callers, a released contract, stored data, replay, wire values).
    compatibility: bool = False
    confidence: float = 0.0
    id: str = ""
    status: str = "open"  # open | fixed | wontfix | stale
    round: int = 1  # the round that found it
    fixed_round: int = (
        0  # the round that resolved it (0 = open, or resolved before this was recorded)
    )
    fixed_by: str = (
        ""  # code-gone | verified | dismissed (a person closed it with a reason)
    )
    dismissed_by: str = ""  # GitHub login of whoever ran `/lens dismiss`
    dismiss_reason: str = ""

    def fingerprint(self) -> str:
        ev = " ".join((self.evidence or "").split())[:160]
        key = f"{self.category}|{self.path}|{ev or self.title.lower()}"
        return "F-" + hashlib.sha1(key.encode()).hexdigest()[:6]

    def __post_init__(self) -> None:
        normalise(self)


@dataclass
class PRState:
    """Everything lens remembers about one PR."""

    reviewed_head: str = ""
    reviewed_base: str = ""
    model: str = ""
    config_hash: str = ""
    round: int = 0
    dry_rounds: int = 0
    findings: list[Finding] = field(default_factory=list)
    ledger: dict[str, Any] = field(default_factory=dict)
    approach: dict[str, Any] = field(default_factory=dict)  # once-per-PR approach check
    # Non-blocking reminders from the PR's changed paths (lens/advisory.py): shown in
    # the summary, never findings, so verify never has to close them.
    advisories: list[str] = field(default_factory=list)
    pending_files: list[str] = field(
        default_factory=list
    )  # left unreviewed by a failure
    # Changed source the review meant to read and could not: too large, or past
    # the bundle cap (path -> why). Recomputed every round, since each such file rides
    # along with the next review; while any is listed the review is incomplete:
    # never green, never approved. A retry cannot help, so they are not pending.
    unread: dict[str, str] = field(default_factory=dict)
    history: list[dict[str, Any]] = field(default_factory=list)

    def open_findings(self, severities: tuple[str, ...] = SEVERITIES) -> list[Finding]:
        return [
            f for f in self.findings if f.status == "open" and f.severity in severities
        ]

    def encode(
        self,
        body_keep: int = BODY_KEEP,
        *,
        evidence_keep: int | None = None,
        drop_resolved: int = 0,
        drop_quotes: int = 0,
        drop_open: int = 0,
    ) -> str:
        """The state as a hidden comment block under `STATE_MARKER`, cut to fit
        a comment (`reviewer_core.codec.shrink` says what is kept and what each
        last resort leaves out)."""
        data = asdict(self)
        rows = shrink(
            self.findings,
            data["findings"],
            body_keep,
            evidence_keep=evidence_keep,
            drop_resolved=drop_resolved,
            drop_quotes=drop_quotes,
            drop_open=drop_open,
        )
        return pack({**data, "findings": rows}, STATE_MARKER)

    @classmethod
    def decode(cls, comment_body: str) -> PRState | None:
        return decode_state(cls, Finding, comment_body, STATE_MARKER)
