"""The parts of the PR summary both reviewers render the same way: the
resolved table, the spiral note, a finding's location, the verdict kept within
GitHub's comment limit, and the review state cut to fit the summary comment.

What differs per reviewer (its "how it was closed" wording, its finding
details, its verdict text) is passed in; each reviewer binds it once in its
`review.py`.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from collections.abc import Callable, Mapping
from typing import Any

from .bundle import Bundle
from .codec import EVIDENCE_KEEP_RESOLVED, quote_stored

COMMENT_LIMIT = 64_000  # GitHub's cap is 65,536 characters; keep a margin


def run_failed(res: Any) -> bool:
    """A model/transport failure, as opposed to a deliberate budget stop."""
    return bool(res.preflight_error) or any(
        b.stop in ("llm_error", "fatal", "refused") for b in res.bundles
    )


NO_REVIEW_FILES_SHOWN = 5  # files named in a no-review or shallow-review note


def shallow_note(result: Any, bundles: list[Bundle], command: str) -> str:
    """The incomplete reason for a bundle the context ceiling stopped early
    (`BundleResult.shallow`): it read little past its own diff, so what it
    found is not a full review of its files, and they are retried."""
    paths = next((b.paths for b in bundles if b.label == result.label), [])
    shown = ", ".join(f"`{p}`" for p in paths[:NO_REVIEW_FILES_SHOWN])
    if len(paths) > NO_REVIEW_FILES_SHOWN:
        shown += f" and {len(paths) - NO_REVIEW_FILES_SHOWN} more"
    return (
        f"Bundle `{result.label}` was reviewed shallowly: it reached the context "
        f"ceiling at turn {result.ceiling_turn} of {result.turn_budget}, so its "
        f"{len(result.findings) + len(result.unplaced)} finding(s) do not cover it "
        f"({shown}); `{command}` retries it"
    )


SEV_ICON = {"critical": "🔴", "high": "🟠", "medium": "🟡", "low": "⚪"}


def how(fixed_by: Mapping[str, str], f: Any) -> str:
    if f.fixed_by == "dismissed":
        why = f": {f.dismiss_reason}" if f.dismiss_reason else ""
        return f"dismissed by @{f.dismissed_by}{why}".replace("|", "/")
    if f.fixed_by == "rechecked":
        why = f": {f.dismiss_reason}" if f.dismiss_reason else ""
        return f"re-checked at @{f.dismissed_by}'s request{why}".replace("|", "/")
    return fixed_by.get(f.fixed_by, "—")


def resolved_section(fixed_by: Mapping[str, str], st: Any) -> list[str]:
    """Resolved findings keep what they were, so editing the summary in place loses nothing."""
    fixed = sorted(
        (f for f in st.findings if f.status in ("fixed", "wontfix")),
        key=lambda f: (f.fixed_round, f.id),
    )
    if not fixed:
        return []
    out = [
        f"\n<details><summary>✔️ Resolved ({len(fixed)})</summary>\n",
        "| id | severity | where | finding | found | resolved | how |",
        "|---|---|---|---|---|---|---|",
    ]
    for f in fixed:
        where = (
            f"`{f.path}:{f.line or f.head_line}`"
            if (f.line or f.head_line)
            else f"`{f.path}`"
        )
        when = f"round {f.fixed_round}" if f.fixed_round else "—"
        out.append(
            f"| {f.id} | {SEV_ICON[f.severity]} {f.severity} | {where} | {f.title} "
            f"| round {f.round} | {when} | {how(fixed_by, f)} |"
        )
    out.append("\n</details>")
    return out


def spiral_lines(res: Any) -> list[str]:
    return [
        f"\n🔁 **Worth stepping back:** `{path}` has drawn new blocking findings in rounds "
        f"{', '.join(map(str, rounds))}. Each fix is uncovering another case; consider simplifying "
        "the approach instead of patching case by case."
        for path, rounds in res.spiral
    ]


def where(f: Any, blob_base: str) -> str:
    """The finding's location, linked to the file at the reviewed commit."""
    line = f.line or f.head_line
    label = f"{f.path}:{line}" if line else f.path
    if blob_base:
        url = f"{blob_base}/{urllib.parse.quote(f.path, safe='/')}"
        where = f"[`{label}`]({url}" + (f"#L{line}" if line else "") + ")"
    else:
        where = f"`{label}`"
    if f.scope == "unchanged":
        where += " (unchanged code: same pattern)"
    return where


STATE_TOO_LARGE = (
    "\n> ⚠️ This pull request's review state is too large for one comment: the "
    "tables are not shown, and stored quoted code is shortened. Every open "
    "finding and its id are still tracked.\n"
)


def quotes_not_stored(n: int) -> str:
    return (
        "\n> ⚠️ This pull request's review state is too large for one comment: the "
        f"tables are not shown, resolved findings are not stored, and {n} open "
        "finding(s) are stored without their quoted code. Every open finding and its "
        "id are still tracked; one without its quote stays open until a re-check "
        "judges it.\n"
    )


def open_not_stored(n: int) -> str:
    return (
        "\n> ⚠️ This pull request's review state is too large for one comment even "
        f"without quoted code: {n} open finding(s), lowest severity first, could not "
        "be stored. If their code is still there, a later round can raise them again.\n"
    )


STATE_NOT_STORED = (
    "\n> ⚠️ This pull request's review state is too large for one comment and "
    "could not be stored: the next round reviews this pull request afresh.\n"
)


def fewest(most: int, fits: Callable[[int], bool]) -> int | None:
    """The fewest of `most` things to leave out for `fits`, or None when even all
    of them is not enough. A bisection: the size only shrinks as more are left out.
    The value returned is always one `fits` was checked true for."""
    if most <= 0 or not fits(most):
        return None
    lo, hi = 1, most
    while lo < hi:
        mid = (lo + hi) // 2
        if fits(mid):
            hi = mid
        else:
            lo = mid + 1
    return lo


def fit_state(lean: str, top: str, st: Any) -> str:
    """The summary when even the lean view and the stored bodies at 0 are over
    the limit: GitHub would refuse the edit, and the next run would read the
    previous state. Cut in this order until it fits: open findings' quoted code
    to its leading lines (whole lines, so free resolution still matches), the
    view to its first lines, the quoted code to its first line, then the oldest
    resolved findings.

    Past that, only open findings are left, and their first lines can still be
    too long (a quote is one minified line). Then the largest quotes are left out,
    the fewest that fit: each such finding keeps its id, title and place, stays
    open, and is never resolved for a quote that is not there (`quote_stored`).
    With every quote out, a finding is a title (≤120 characters), a path and a few
    numbers, so only hundreds of open findings could still be over; then the
    fewest open findings are left out, lowest severity and newest first. Should
    the state be too large with none of them (only its bounded round history,
    ledger and notes are left), the summary goes without a state block: GitHub
    accepts it, and the next round starts afresh instead of reading a stale one.
    Every value returned here is within the limit."""
    for text, keep in (
        (lean, EVIDENCE_KEEP_RESOLVED),
        (top + STATE_TOO_LARGE, EVIDENCE_KEEP_RESOLVED),
        (top + STATE_TOO_LARGE, 0),
    ):
        body = text + st.encode(body_keep=0, evidence_keep=keep)
        if len(body) <= COMMENT_LIMIT:
            return body

    def fits(body: str) -> bool:
        return len(body) <= COMMENT_LIMIT

    def dropping(n: int) -> str:
        return (
            top
            + STATE_TOO_LARGE
            + st.encode(body_keep=0, evidence_keep=0, drop_resolved=n)
        )

    resolved = sum(1 for f in st.findings if f.status != "open")
    n = fewest(resolved, lambda k: fits(dropping(k)))
    if n is not None:
        return dropping(n)

    def unquoting(n: int) -> str:
        return (
            top
            + quotes_not_stored(n)
            + st.encode(
                body_keep=0, evidence_keep=0, drop_resolved=resolved, drop_quotes=n
            )
        )

    quoted = sum(1 for f in st.findings if f.status == "open" and quote_stored(f))
    n = fewest(quoted, lambda k: fits(unquoting(k)))
    if n is not None:
        return unquoting(n)

    def leaving(n: int) -> str:
        return (
            top
            + open_not_stored(n)
            + st.encode(
                body_keep=0,
                evidence_keep=0,
                drop_resolved=resolved,
                drop_quotes=quoted,
                drop_open=n,
            )
        )

    n = fewest(len(st.open_findings()), lambda k: fits(leaving(k)))
    if n is not None:
        return leaving(n)
    return top[: COMMENT_LIMIT - len(STATE_NOT_STORED)] + STATE_NOT_STORED


def details_block(
    details: Callable[[Any, str, int | None], str],
    opened: list[Any],
    blob_base: str,
    chars: int | None,
) -> list[str]:
    if not opened:
        return []
    return [
        "**Details** — each finding, what goes wrong, and a suggested change:\n",
        *(details(f, blob_base, chars) for f in opened),
        "",
    ]


def verify_cut_off_report(
    cut_off_line: Callable[[Any], str], res: Any
) -> dict[str, Any] | None:
    """The cut-off for machine readers: which items, the budget they had, the
    opt-in, and the same guidance the verdict gives. None when nothing was cut off."""
    if not res.verify_cut_off:
        return None
    return {
        "items": res.verify_cut_off,
        "max_tokens": res.verify_max_tokens,
        "opt_in_tokens": res.verify_opt_in_tokens,
        "opted_in": res.verify_opted_in,
        "message": cut_off_line(res),
    }


def verdict_brief(
    brief: Callable[[Any, str, int | None], str], res: Any, summary_url: str
) -> str:
    """The verdict, kept within GitHub's comment limit: this round's new findings are
    shown in full, then shortened, then listed by title (the summary has them all)."""
    for chars in (None, 600, 200, 0):
        body = brief(res, summary_url, chars)
        if len(body) <= COMMENT_LIMIT:
            return body
    return body[: COMMENT_LIMIT - 200] + "\n\n… (truncated: see the full summary)"


def to_json(
    cut_off_report: Callable[[Any], dict[str, Any] | None],
    skipped_report: Callable[[Any], dict[str, Any] | None],
    res: Any,
) -> str:
    st = res.state
    return json.dumps(
        {
            "action": res.action,
            "incomplete": res.incomplete,
            "reason": res.reason,
            "mode": res.mode,
            "new": [f.__dict__ for f in res.new_findings],
            "unplaced": [f.__dict__ for f in res.unplaced],
            "resolved_free": res.resolved_free,
            "resolved_verified": res.resolved_verified,
            "verify_cut_off": cut_off_report(res),
            "verify_skipped": skipped_report(res),
            "skipped_files": res.skipped_files,
            "bundles": [
                {
                    "label": b.label,
                    "turns": b.turns,
                    "tools": b.tool_calls,
                    "stop": b.stop,
                    "error": b.error,
                    "found": len(b.findings),
                    "unplaced": len(b.unplaced),
                    "reflector_removed": len(b.removed_by_reflector),
                }
                for b in res.bundles
            ],
            "ledger": st.ledger if st else {},
        },
        indent=2,
        default=str,
    )


def code_span(text: str) -> str:
    """`text` as a Markdown code span it cannot break out of. Paths and code
    come from the PR, so a backtick in one must not close the span and let the
    rest render as Markdown in the reviewer's own summary: the fence is longer
    than any backtick run inside, and line breaks (which would end the line the
    span sits on) become spaces."""
    text = re.sub(r"[\r\n]+", " ", text)
    runs = [len(m) for m in re.findall(r"`+", text)]
    if not runs:
        return f"`{text}`"
    fence = "`" * (max(runs) + 1)
    return f"{fence} {text} {fence}"


def capped(text: str, chars: int | None) -> str:
    """`text` cut to `chars` characters with an ellipsis; whole when `chars` is None."""
    return text if chars is None or len(text) <= chars else text[:chars].rstrip() + " …"


def no_state_marker(marker: str, text: str) -> str:
    """The summary with the state marker's name made inert.

    Finding titles and bodies come from the model, which reads the pull
    request. Text that spelled out a state block would otherwise sit in the
    same comment as the real one. The real block is appended after this and
    is the last in the comment, which is the one the state decoder reads; this
    keeps the visible text from containing a second well-formed block at all."""
    return text.replace(marker + ":", marker + "\u200b:")
