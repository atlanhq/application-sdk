"""Who may dismiss a blocking finding: a value each reviewer declares.

`dismiss` closes findings the team decided not to fix. Whether the PR's own
author may close a blocking (critical or high) one is a policy, not a code
path: each reviewer declares it in its `config.toml` (`[dismiss] blocking`),
and the one `dismiss` rule here reads it. The two reviewers once held the rule
as two forks of the same function, and a fix to one left the other behind
(FND-6149).
"""

from __future__ import annotations

from enum import StrEnum

from .codec import BLOCKING


class DismissPolicy(StrEnum):
    """Who may dismiss a blocking finding."""

    # Anyone who may trigger the reviewer, the PR author included: the reason
    # and who gave it are on record in the summary.
    ANYONE = "anyone"
    # Someone other than the PR author: a second person agrees it can ship.
    NOT_AUTHOR = "not-author"


def policy_error(raw: object) -> str:
    """Why `raw` is not a dismiss policy, or "" when it is one."""
    # TOML can give any type here (`blocking = []`): only a string can be a
    # policy, and a list must not reach the set lookup, which would raise.
    if isinstance(raw, str) and raw in {p.value for p in DismissPolicy}:
        return ""
    allowed = ", ".join(f'"{p.value}"' for p in DismissPolicy)
    return f"dismiss.blocking must be one of {allowed}, not {raw!r}."


def refusal(
    policy: DismissPolicy, fid: str, severity: str, *, actor: str, pr_author: str
) -> str:
    """Why `actor` may not dismiss finding `fid` of `severity` on a PR opened by
    `pr_author`, or "" when they may. A finding below blocking severity may be
    dismissed by anyone under every policy."""
    if (
        policy is DismissPolicy.NOT_AUTHOR
        and severity in BLOCKING
        and actor
        and actor == pr_author
    ):
        return (
            f"`{fid}` is {severity}: the PR author can't dismiss a blocking finding "
            "— ask a reviewer"
        )
    return ""
