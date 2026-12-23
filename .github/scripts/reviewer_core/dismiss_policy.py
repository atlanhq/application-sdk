"""Who may dismiss a blocking finding: a value each reviewer declares.

`dismiss` closes findings the team decided not to fix. Whether the PR's own
author may close a blocking (critical or high) one is a policy, not a code
path: each reviewer declares it in its `config.toml` (`[dismiss] blocking`),
and the one `dismiss` rule here reads it. The two reviewers once held the rule
as two forks of the same function, and a fix to one left the other behind
(FND-6149).
"""

from __future__ import annotations

from collections.abc import Callable
from enum import StrEnum

from .codec import BLOCKING


class DismissPolicy(StrEnum):
    """Who may dismiss a blocking finding."""

    # Anyone who may trigger the reviewer, the PR author included: the reason
    # and who gave it are on record in the summary.
    ANYONE = "anyone"
    # Someone other than the PR author: a second person agrees it can ship.
    NOT_AUTHOR = "not-author"
    # As NOT_AUTHOR, except that a PR author who is an admin of the repository
    # (read live, see `refusal`) may dismiss on their own PR. The reason and who
    # gave it stay on record in the summary.
    NOT_AUTHOR_UNLESS_ADMIN = "not-author-unless-admin"


def policy_error(raw: object) -> str:
    """Why `raw` is not a dismiss policy, or "" when it is one."""
    # TOML can give any type here (`blocking = []`): only a string can be a
    # policy, and a list must not reach the set lookup, which would raise.
    if isinstance(raw, str) and raw in {p.value for p in DismissPolicy}:
        return ""
    allowed = ", ".join(f'"{p.value}"' for p in DismissPolicy)
    return f"dismiss.blocking must be one of {allowed}, not {raw!r}."


def refusal(
    policy: DismissPolicy,
    fid: str,
    severity: str,
    *,
    actor: str,
    pr_author: str,
    is_admin: Callable[[str], bool] | None = None,
) -> str:
    """Why `actor` may not dismiss finding `fid` of `severity` on a PR opened by
    `pr_author`, or "" when they may. A finding below blocking severity may be
    dismissed by anyone under every policy.

    `is_admin(login)` answers whether a person is an admin of the repository,
    read live from GitHub. It is called only when the answer decides: under
    NOT_AUTHOR_UNLESS_ADMIN, for the PR author on a blocking finding. Without
    it, or when it raises, the author is refused: authorisation never fails
    open."""
    if (
        policy is DismissPolicy.ANYONE
        or severity not in BLOCKING
        or not actor
        or actor != pr_author
    ):
        return ""
    if policy is DismissPolicy.NOT_AUTHOR_UNLESS_ADMIN:
        try:
            admin = is_admin is not None and is_admin(actor) is True
        except Exception:  # noqa: BLE001 - any failed lookup is a refusal
            admin = False
        if admin:
            return ""
        return (
            f"`{fid}` is {severity}: the PR author can't dismiss a blocking finding "
            "unless they are a repository admin — ask a reviewer"
        )
    return (
        f"`{fid}` is {severity}: the PR author can't dismiss a blocking finding "
        "— ask a reviewer"
    )
