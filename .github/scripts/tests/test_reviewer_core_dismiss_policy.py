"""Who may dismiss a blocking finding is a value each reviewer declares
(`[dismiss] blocking` in its config.toml), read by one rule
(`reviewer_core.dismiss_policy`), not a fork of `dismiss` (FND-6149).

Every declared value is exercised through both reviewers' `dismiss`, so the
policy behaves the same whichever reviewer declares it.
"""

from __future__ import annotations

from pathlib import Path
from types import ModuleType
from typing import Any

import _connector_reviewer_support as cr_support
import _lens_support as lens_support
import pytest
from connector_reviewer import config as cr_config
from connector_reviewer import findings as cr_findings
from connector_reviewer import review as cr_review
from lens import config as lens_config
from lens import findings as lens_findings
from lens import review as lens_review
from reviewer_core.dismiss_policy import DismissPolicy, policy_error, refusal

SCRIPTS = Path(__file__).resolve().parents[1]
CONFIG_DIRS = {
    "lens": SCRIPTS.parent / "lens",
    "connector_reviewer": SCRIPTS.parent / "connector-reviewer",
}
REVIEWERS = {
    "lens": (lens_review, lens_findings, lens_support, lens_config),
    "connector_reviewer": (cr_review, cr_findings, cr_support, cr_config),
}

AUTHOR = "author"
OTHER = "reviewer"


def _seeded(reviewer: str, severity: str) -> tuple[Any, str]:
    """A fake GitHub holding the reviewer's summary with one open finding of
    `severity`, and that finding's id."""
    review, findings, support, _ = REVIEWERS[reviewer]
    f = findings.Finding("a.py", 3, severity, "bug", "t", "b", "x = 1")
    state = findings.PRState(reviewed_head="h1", round=1, findings=[f])
    gh = support.fake_github()
    gh.comments.append(
        {
            "id": 1,
            "body": f"{review.SUMMARY_MARKER}\n{state.encode()}",
            "user": {"login": "atlan-app-fleet[bot]"},
        }
    )
    return gh, f.id


def _dismiss(
    review: ModuleType, gh: Any, fid: str, actor: str, policy: DismissPolicy
) -> Any:
    return review.dismiss(
        gh, 1, [fid], "accepted", actor=actor, pr_author=AUTHOR, policy=policy
    )


# What each policy decides: (policy, severity, actor) -> dismissed.
CASES = [
    (DismissPolicy.ANYONE, "high", AUTHOR, True),
    (DismissPolicy.ANYONE, "critical", AUTHOR, True),
    (DismissPolicy.ANYONE, "high", OTHER, True),
    (DismissPolicy.NOT_AUTHOR, "high", AUTHOR, False),
    (DismissPolicy.NOT_AUTHOR, "critical", AUTHOR, False),
    (DismissPolicy.NOT_AUTHOR, "high", OTHER, True),
    (DismissPolicy.NOT_AUTHOR, "medium", AUTHOR, True),
    (DismissPolicy.NOT_AUTHOR, "low", AUTHOR, True),
]


def test_every_declared_value_is_covered():
    """A policy value added later fails here until a case decides it."""
    assert {p for p, *_ in CASES} == set(DismissPolicy)


@pytest.mark.parametrize("reviewer", sorted(REVIEWERS))
@pytest.mark.parametrize(("policy", "severity", "actor", "dismissed"), CASES)
def test_dismiss_follows_the_declared_policy(
    reviewer: str, policy: DismissPolicy, severity: str, actor: str, dismissed: bool
):
    review = REVIEWERS[reviewer][0]
    gh, fid = _seeded(reviewer, severity)
    res = _dismiss(review, gh, fid, actor, policy)
    assert (res.action == "dismissed") is dismissed
    if dismissed:
        assert not res.reason
    else:
        assert "the PR author can't dismiss a blocking finding" in res.reason
        assert "the PR author can't dismiss a blocking finding" in gh.posted[-1]


@pytest.mark.parametrize("policy", list(DismissPolicy))
def test_the_rule_names_the_finding_it_refuses(policy: DismissPolicy):
    why = refusal(policy, "F-abc123", "high", actor=AUTHOR, pr_author=AUTHOR)
    assert bool(why) is (policy is DismissPolicy.NOT_AUTHOR)
    assert not why or why.startswith("`F-abc123` is high")


def test_an_unknown_actor_is_never_taken_for_the_author():
    """An empty actor (no login on the comment) is not the PR author, even when
    the author is unknown too."""
    assert not refusal(DismissPolicy.NOT_AUTHOR, "F-1", "high", actor="", pr_author="")


@pytest.mark.parametrize("reviewer", sorted(REVIEWERS))
def test_each_reviewer_declares_its_policy_in_its_config(reviewer: str):
    """The shipped config.toml declares the value outright, and it is the one
    `dismiss` defaults to when no config is passed (tests, a dry run)."""
    _, _, _, config = REVIEWERS[reviewer]
    text = (CONFIG_DIRS[reviewer] / "config.toml").read_text(encoding="utf-8")
    assert "\n[dismiss]\n" in text
    cfg = config.load_config(CONFIG_DIRS[reviewer])
    assert not config.validate(cfg)
    assert cfg.dismiss_blocking is config.Config.dismiss_blocking


@pytest.mark.parametrize("reviewer", sorted(REVIEWERS))
@pytest.mark.parametrize("policy", list(DismissPolicy))
def test_a_config_may_declare_any_policy(
    reviewer: str, policy: DismissPolicy, tmp_path: Path
):
    config = REVIEWERS[reviewer][3]
    (tmp_path / "config.toml").write_text(f'[dismiss]\nblocking = "{policy}"\n')
    assert config.load_config(tmp_path).dismiss_blocking is policy


@pytest.mark.parametrize("reviewer", sorted(REVIEWERS))
@pytest.mark.parametrize("raw", ['"author"', "true", '""', "[]", "{}", "1"])
def test_an_undeclared_value_refuses_to_run(reviewer: str, raw: str, tmp_path: Path):
    """A typo must not quietly fall back to a policy nobody declared."""
    config = REVIEWERS[reviewer][3]
    (tmp_path / "config.toml").write_text(f"[dismiss]\nblocking = {raw}\n")
    errs = config.validate(config.load_config(tmp_path))
    assert any(e.startswith("dismiss.blocking must be one of") for e in errs)
    assert policy_error("anyone") == "" and policy_error("not-author") == ""
