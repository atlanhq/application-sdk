"""connector-reviewer: triage of mechanical changes, exempt pull requests, and changes made only of deletions."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from _connector_reviewer_fixtures import *  # noqa: F403 - pytest collects the shared fixtures from here
from _connector_reviewer_support import (
    _GET_X_DEF,
    _GET_X_NEW,
    _GET_X_OLD,
    COMMENT,
    DIFF,
    DISPOSE_DIFF,
    RESYNC,
    SRC_V2,
    SRC_V2_NEXT,
    Script,
    _classify,
    _factory,
    _file_diff,
    _kind,
    _recheck,
    _review_script,
    _sent,
    _udiff,
    _verdict,
    _verify_requests,
    _ws,
    cfg_for,
    chained,
    decode_state,
    fake_github,
    principles_of,
    response,
    state_of,
    tool_call,
)
from connector_reviewer import agent as agent_mod
from connector_reviewer import exempt as exempt_mod
from connector_reviewer import report as report_mod
from connector_reviewer import review as review_mod
from connector_reviewer.config import load_config
from connector_reviewer.findings import Finding
from connector_reviewer.github import GitHub, GitHubError
from connector_reviewer.principles import (
    PrincipleSet,
)
from connector_reviewer.review import (
    run,
)
from connector_reviewer.tools import (
    Workspace,
)
from reviewer_core.diff import (
    anchor,
    in_removed_lines,
    parse_unified_diff,
)
from reviewer_core.index import build_index
from reviewer_core.select import select_files
from reviewer_core.triage import ast_identical, triage

# ---- triage: mechanical change never reaches the model ------------------------------------------------------


def test_ast_identical_ignores_formatting_comments_and_docstrings_only():
    old = 'def f(a,b):\n    """Old doc."""\n    return a+b  # sum\n'
    new = "def f(a, b):\n    return a + b\n"
    assert ast_identical(old, new)
    assert not ast_identical(old, "def f(a, b):\n    return a - b\n")
    assert not ast_identical("def f(:\n", new)  # unparseable is never "identical"


def test_triage_sets_aside_whitespace_imports_renames_and_duplicates():
    files = parse_unified_diff(
        _file_diff(
            "a.py", ["import os", "import sys"], ["import sys", "import os"]
        )  # imports only
        + _file_diff("b.md", ["some   text"], ["some text"])  # whitespace only
        + "".join(
            _file_diff(f"r{i}.py", [f"x = get_x({i})"], [f"x = fetch_x({i})"])
            for i in range(3)
        )  # rename x3
        + "".join(
            _file_diff(f"d{i}.yaml", ["timeout: 30"], ["timeout: 60"]) for i in range(3)
        )  # duplicate x3
        + _file_diff("real.py", ["    return a"], ["    return a / b"])  # real change
        + _GET_X_DEF  # the renamed function's own definition
    )
    t = triage(files, _GET_X_OLD, _GET_X_NEW)
    assert [f.path for f in t.reviewed] == [
        "d0.yaml",
        "real.py",
    ]  # the duplicate is reviewed ONCE
    assert t.renames == [("get_x", "fetch_x")]
    assert set(t.duplicate_of) == {"d1.yaml", "d2.yaml"}
    assert "imports only" in t.mechanical and "whitespace-only" in t.mechanical
    assert set(t.mechanical["mechanical rename"]) == {
        "r0.py",
        "r1.py",
        "r2.py",
        "x_def.py",
    }


def test_a_one_off_swap_is_an_edit_not_a_rename():
    files = parse_unified_diff(
        _file_diff("x.py", ["    return retries"], ["    return timeout"])
    )
    assert [f.path for f in triage(files, {}, {}).reviewed] == ["x.py"]


def test_a_file_mixing_real_and_mechanical_hunks_keeps_only_the_real_ones():
    path = "m.py"
    diff = (
        f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
        "@@ -1,1 +1,1 @@\n-import os\n+import os, sys\n"
        "@@ -10,1 +10,1 @@\n-    return a\n+    return a / b\n"
    )
    [fd] = triage(parse_unified_diff(diff), {}, {}).reviewed
    assert len(fd.hunks) == 1 and "a / b" in fd.render()


def test_a_library_name_swapped_across_files_is_line_reviewed_not_a_rename():
    """FND-5316: a live review withheld nine files as "mechanical rename" whose
    swaps were `logger.error` -> `logger.warning` and `json` -> `orjson`. Neither
    name is defined in the repository, so neither is a rename: both change
    what the code does, and every hunk goes to the line review. A local
    variable called `error` does not make the method `error` a repo member."""
    logger_swaps = "".join(
        _file_diff(
            f"app/m{i}.py",
            [f'    logger.error("failed %s", e{i})'],
            [f'    logger.warning("failed %s", e{i})'],
        )
        for i in range(3)
    )
    json_swaps = "".join(
        _file_diff(
            f"app/j{i}.py",
            [f"    return json.dumps(v{i})"],
            [f"    return orjson.dumps(v{i})"],
        )
        for i in range(3)
    )
    files = parse_unified_diff(logger_swaps + json_swaps)
    # Each file binds `json`/`orjson` by import only, and `error`/`warning` as locals.
    old = {
        **{
            f"app/m{i}.py": "import logging\nerror = warning = None\nlogger = logging.getLogger()\n"
            f'def f(e{i}):\n    logger.error("failed %s", e{i})\n'
            for i in range(3)
        },
        **{f"app/j{i}.py": "import json\n" for i in range(3)},
    }
    new = {
        **{
            f"app/m{i}.py": "import logging\nerror = warning = None\nlogger = logging.getLogger()\n"
            f'def f(e{i}):\n    logger.warning("failed %s", e{i})\n'
            for i in range(3)
        },
        **{f"app/j{i}.py": "import orjson\n" for i in range(3)},
    }
    t = triage(files, old, new)
    assert sorted(f.path for f in t.reviewed) == sorted(fd.path for fd in files)
    assert t.renames == [] and "mechanical rename" not in t.mechanical


def test_a_swapped_import_module_is_not_imports_only():
    """`import json` -> `import orjson` changes which code runs (FND-5316)."""
    swapped = parse_unified_diff(
        _file_diff("app/echo.py", ["import json"], ["import orjson"])
    )
    assert [f.path for f in triage(swapped, {}, {}).reviewed] == ["app/echo.py"]
    moved = parse_unified_diff(
        _file_diff(
            "app/a.py", ["from app.util import f"], ["from app.helpers import f"]
        )
    )
    assert [f.path for f in triage(moved, {}, {}).reviewed] == ["app/a.py"]


def test_an_import_of_a_module_this_pr_renames_stays_imports_only():
    diff = (
        "diff --git a/app/util.py b/app/helpers.py\nsimilarity index 100%\n"
        "rename from app/util.py\nrename to app/helpers.py\n"
        + _file_diff(
            "app/a.py", ["from app.util import f"], ["from app.helpers import f"]
        )
    )
    t = triage(parse_unified_diff(diff), {}, {})
    assert t.reviewed == [] and t.mechanical == {"imports only": ["app/a.py"]}


def test_a_rename_of_a_repo_function_or_method_stays_mechanical():
    """True local renames keep being set aside: the old name is defined in a
    base copy, the new one in a head copy, by a def or as a class member."""
    calls = "".join(
        _file_diff(f"r{i}.py", [f"x = get_x({i})"], [f"x = fetch_x({i})"])
        for i in range(3)
    )
    t = triage(parse_unified_diff(calls + _GET_X_DEF), _GET_X_OLD, _GET_X_NEW)
    assert t.renames == [("get_x", "fetch_x")]
    assert set(t.mechanical["mechanical rename"]) == {
        "r0.py",
        "r1.py",
        "r2.py",
        "x_def.py",
    }
    methods = "".join(
        _file_diff(
            f"c{i}.py",
            [f"        y = self.read_all({i})"],
            [f"        y = self.read_every({i})"],
        )
        for i in range(3)
    ) + _file_diff(
        "client.py", ["    def read_all(self, i):"], ["    def read_every(self, i):"]
    )
    old = {"client.py": "class Client:\n    def read_all(self, i):\n        return i\n"}
    new = {
        "client.py": "class Client:\n    def read_every(self, i):\n        return i\n"
    }
    t = triage(parse_unified_diff(methods), old, new)
    assert t.renames == [("read_all", "read_every")] and t.reviewed == []
    # The same swap with no definition on either side is an edit.
    assert len(triage(parse_unified_diff(methods), {}, {}).reviewed) == 4


def test_a_library_member_swap_is_not_blessed_by_an_unrelated_rename():
    """lens F-80e1ac: member names were pooled across files, so a changed
    helper that renames its own `error` to `warning` made `logger.error` ->
    `logger.warning` at three call sites a "rename". A member swap is a rename
    only after a receiver of this repository: `self`, `cls`, a class or a
    changed module defined here."""
    calls = "".join(
        _file_diff(
            f"app/m{i}.py",
            [f'    logger.error("failed %s", e{i})'],
            [f'    logger.warning("failed %s", e{i})'],
        )
        for i in range(3)
    ) + _file_diff("app/levels.py", ["def error():"], ["def warning():"])
    old = {"app/levels.py": "def error():\n    return 1\n"}
    new = {"app/levels.py": "def warning():\n    return 1\n"}
    t = triage(parse_unified_diff(calls), old, new)
    assert sorted(f.path for f in t.reviewed if "/m" in f.path) == [
        "app/m0.py",
        "app/m1.py",
        "app/m2.py",
    ]
    # Through the module that defines it, the same rename is mechanical.
    via_module = "".join(
        _file_diff(
            f"app/u{i}.py", [f"    levels.error({i})"], [f"    levels.warning({i})"]
        )
        for i in range(3)
    ) + _file_diff("app/levels.py", ["def error():"], ["def warning():"])
    t = triage(parse_unified_diff(via_module), old, new)
    assert t.reviewed == []


def test_an_import_that_swaps_a_name_or_alias_is_not_imports_only():
    """lens F-f160ec: `from m import f as send` -> `from m import g as send`
    keeps the module but binds `send` to other code."""
    for old, new in (
        ("from m import f as send", "from m import g as send"),
        ("from pkg import safe", "from pkg import unsafe"),
        ("import a.b as c", "import a.d as c"),
    ):
        diff = parse_unified_diff(_file_diff("app/x.py", [old], [new]))
        assert [f.path for f in triage(diff, {}, {}).reviewed] == ["app/x.py"]
    # A name added to an import list is still imports only.
    added = parse_unified_diff(
        _file_diff("app/x.py", ["from m import f"], ["from m import f, g"])
    )
    assert triage(added, {}, {}).reviewed == []


def test_the_mechanical_box_lists_only_files_the_model_never_saw(
    repo: Path, tmp_path: Path
):
    """FND-5316: triage notes a reason per HUNK, and the summary's box ("not
    sent to the model") counted every file with one mechanical hunk, so a file
    whose import hunk was set aside and whose real change was reviewed, and
    carried findings, was listed as never sent. Only a file with nothing left
    to review is withheld; the run report and the approach check say the same."""
    mixed = (
        "diff --git a/app/mixed.py b/app/mixed.py\n--- a/app/mixed.py\n+++ b/app/mixed.py\n"
        "@@ -1,1 +1,1 @@\n-import os\n+import os, sys\n"
        "@@ -10,1 +10,1 @@\n-    return a\n+    return a / b\n"
    )
    imports = _file_diff("app/imports.py", ["import os"], ["import os, sys"])
    gh = fake_github()
    gh.diffs[("b0", "h1")] = mixed + imports
    script = Script()
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=PrincipleSet(),
        client_factory=_factory(script),
    )
    # The mixed file's real hunk is sent to the model.
    assert any("return a / b" in _sent(r) for r in script.requests)
    body = gh.comments[0]["body"]
    assert "<details><summary>1 file(s) with mechanical changes" in body
    box = body.split("<details><summary>1 file(s) with mechanical changes")[1]
    box = box.split("</details>")[0]
    assert "`app/imports.py`" in box and "app/mixed.py" not in box
    assert res.triage.summary_lines() == ["imports only: 1 file(s)"]
    assert res.triage.withheld() == {"imports only": ["app/imports.py"]}
    rep = report_mod.write(res, 1, str(tmp_path / "run.json"), None)
    assert rep["triage"]["mechanical"] == {"imports only": 1}


def test_a_hundred_file_mechanical_pr_costs_no_review_calls(repo: Path):
    gh = fake_github()
    diff = "".join(
        _file_diff(f"app/m{i}.py", [f"y = get_x({i})"], [f"y = fetch_x({i})"])
        for i in range(100)
    )
    # The renamed function's own definition is in the PR: both names are defined here.
    gh.files[("app/x_def.py", "b0")] = "def get_x(i):\n    return i\n"
    gh.files[("app/x_def.py", "h1")] = "def fetch_x(i):\n    return i\n"
    diff = _file_diff("app/x_def.py", ["def get_x(i):"], ["def fetch_x(i):"]) + diff
    gh.diffs[("b0", "h1")] = diff
    script = Script()
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=PrincipleSet(),
        client_factory=_factory(script),
    )
    assert (
        script.requests == []
    )  # no line review at all; only the (routed) approach check
    assert len(res.triage.mechanical.get("mechanical rename") or []) == 101
    body = gh.comments[0]["body"]
    assert (
        "101 file(s) with mechanical changes" in body and "`get_x` → `fetch_x`" in body
    )
    assert gh.statuses[-1]["state"] == "success"


# ---- exempt pull requests, decided in code (FND-5311) -----------------------------------

RENOVATE = "renovate[bot]"
FLEET = "atlan-app-fleet[bot]"


def test_an_ordinary_pull_request_is_not_exempt():
    assert _classify() is None
    # A bot that opens a pull request like a person does is reviewed like one.
    assert (
        _kind(author="mothership-ai[bot]", commit_authors=["mothership-ai[bot]"])
        is None
    )
    assert _kind(author=FLEET, head_ref="fix/x", commit_authors=[FLEET]) is None


@pytest.mark.parametrize(
    ("author", "ref", "commits"),
    [
        (RENOVATE, "renovate/pyatlan-9.x", [RENOVATE]),
        (FLEET, "renovate/lock-file-maintenance", [FLEET, FLEET, RENOVATE]),
        ("dependabot[bot]", "dependabot/pip/requests-2.33", ["dependabot[bot]"]),
    ],
)
def test_a_dependency_bots_pull_request_is_exempt(author, ref, commits):
    found = _classify(
        author=author, head_ref=ref, commit_authors=commits, paths=["uv.lock"]
    )
    assert found is not None and found.kind == exempt_mod.DEPENDENCY
    assert author in found.why and ref in found.why


@pytest.mark.parametrize(
    "near_miss",
    [
        # A person pushed a commit onto the bot's branch.
        {
            "author": RENOVATE,
            "head_ref": "renovate/x",
            "commit_authors": [RENOVATE, "dev"],
        },
        # A commit GitHub could not attribute to any account.
        {
            "author": RENOVATE,
            "head_ref": "renovate/x",
            "commit_authors": [RENOVATE, ""],
        },
        # A person opened a pull request from a branch named like the bot's.
        {"author": "dev", "head_ref": "renovate/x", "commit_authors": ["dev"]},
        {"author": "dev", "head_ref": "renovate/x", "commit_authors": [RENOVATE]},
        # The bot, but not on a dependency branch.
        {"author": RENOVATE, "head_ref": "feature/x", "commit_authors": [RENOVATE]},
        # The commit authors are not known.
        {"author": RENOVATE, "head_ref": "renovate/x", "commit_authors": []},
        # Another bot is not a dependency bot.
        {"author": RESYNC, "head_ref": "renovate/x", "commit_authors": [RESYNC]},
    ],
)
def test_a_dependency_near_miss_is_reviewed(near_miss):
    assert _kind(**near_miss) is None


MANAGED_PATHS = [
    ".github/workflows/conformance.yaml",
    ".github/workflows/tests.yaml",
    ".github/actions/run-conformance-detect/action.yaml",
    ".github/scripts/release_gate.py",
    ".claude/skills/connector-review/SKILL.md",
    ".claude/settings.json",
    "CLAUDE.md",
    "AGENTS.md",
    "renovate.json",
    "contract_schema.lock.json",
    ".gitignore",
    ".github/connector-reviewer/principles/README.md",
    ".mothership/review-rulesets/connector-app/rules.md",
]


def test_a_resync_that_only_updates_the_reviewer_shim_is_exempt():
    """Bootstrap writes `.github/workflows/connector-reviewer.yaml` (FND-5317). A
    resync that touches only that shim is a resync, in code and in the shipped
    config alike."""
    shim = [".github/workflows/connector-reviewer.yaml"]
    assert ".github/workflows/connector-reviewer.yaml" in exempt_mod.BOOTSTRAP_MANAGED
    found = _classify(
        author=RESYNC,
        head_ref="conformance/resync",
        commit_authors=[RESYNC],
        paths=shim,
    )
    assert found is not None and found.kind == exempt_mod.RESYNC
    shipped = load_config(Path(__file__).resolve().parents[2] / "connector-reviewer")
    assert exempt_mod.is_managed(shim[0], shipped.exempt)
    # The app's own workflows are still its own.
    assert not exempt_mod.is_managed(
        ".github/workflows/connector-review.yaml", shipped.exempt
    )


def test_a_conformance_resync_is_exempt_when_every_file_is_bootstrap_managed():
    found = _classify(
        author=RESYNC,
        head_ref="conformance/resync",
        commit_authors=[RESYNC],
        paths=MANAGED_PATHS,
    )
    assert found is not None and found.kind == exempt_mod.RESYNC
    assert f"all {len(MANAGED_PATHS)} changed file(s) are managed" in found.why


@pytest.mark.parametrize(
    "near_miss",
    [
        # One file bootstrap does not own: the app's own workflow, its source, a principle.
        {"paths": [*MANAGED_PATHS, ".github/workflows/nightly.yaml"]},
        {"paths": [*MANAGED_PATHS, "app/main.py"]},
        {"paths": [*MANAGED_PATHS, ".github/connector-reviewer/principles/rp01-x.md"]},
        {"paths": [*MANAGED_PATHS, "pyproject.toml"]},
        # A person's commit on the resync branch, or one of unknown author.
        {"commit_authors": [RESYNC, "dev"]},
        {"commit_authors": []},
        # No changed file at all is not "every file is managed".
        {"paths": []},
        # Opened by someone else.
        {"author": "dev"},
        {"author": FLEET},
    ],
)
def test_a_resync_near_miss_is_reviewed(near_miss):
    given = {
        "author": RESYNC,
        "head_ref": "conformance/resync",
        "commit_authors": [RESYNC],
        "paths": MANAGED_PATHS,
    }
    assert _kind(**(given | near_miss)) is None


BUMP_FILES = ["pyproject.toml", "uv.lock", "CHANGELOG.md"]
# What release-version-bump.yaml produces: the fleet App opens it, atlan-ci commits.
BUMP_PR = {
    "author": FLEET,
    "head_ref": "bump-version-main",
    "commit_authors": ["atlan-ci"],
    "paths": BUMP_FILES,
}


def test_the_release_bump_is_exempt_and_still_needs_gate_check():
    found = _classify(**BUMP_PR)
    assert found is not None and found.kind == exempt_mod.VERSION_BUMP
    assert "/gate-check" in found.reminder
    assert FLEET in found.why and "bump-version-main" in found.why
    # A changelog-only or lock-only bump is still the bump.
    assert _kind(**(BUMP_PR | {"paths": ["CHANGELOG.md"]})) == exempt_mod.VERSION_BUMP


def test_a_release_bump_the_train_brought_up_to_date_is_still_exempt():
    """FND-6216: the release train refreshes a bump branch that is behind main
    with GitHub's update-branch, a merge commit by its App. That commit cost
    the bump its exemption, and the Release Gate asked for a connector review
    (tableau, teradata, cassandra-dse in W50)."""
    train = "atlan-connectivity-release-train[bot]"
    refreshed = BUMP_PR | {"commit_authors": ["atlan-ci", train]}
    assert _kind(**refreshed) == exempt_mod.VERSION_BUMP
    # The files rule still covers the whole diff, merge commit included.
    assert _kind(**(refreshed | {"paths": [*BUMP_FILES, "app/handler.py"]})) is None
    # The train alone is not the release bump: a bump bot's commit must be there.
    assert _kind(**(BUMP_PR | {"commit_authors": [train]})) is None
    # Nor may it open one.
    assert _kind(**(refreshed | {"author": train})) is None


def test_a_hand_made_bump_version_branch_with_code_is_reviewed():
    """FND-5648: the branch name alone exempted any pull request, and the release
    gate passed it without a review."""
    probe = {
        "author": "some-dev",
        "head_ref": "bump-version-hotfix",
        "commit_authors": ["some-dev"],
        "paths": ["app/handler.py", "app/clients/sql.py"],
    }
    assert _kind(**probe) is None
    assert _kind(**(probe | {"head_ref": "feature/x"})) is None


@pytest.mark.parametrize(
    "near_miss",
    [
        # A person opened it, even with only the three files.
        {"author": "some-dev", "commit_authors": ["some-dev"]},
        {"author": "some-dev"},
        # A person pushed a commit onto the bot's branch.
        {"commit_authors": ["atlan-ci", "some-dev"]},
        # A commit GitHub could not attribute, or authors not known.
        {"commit_authors": ["atlan-ci", ""]},
        {"commit_authors": []},
        # The bot's branch carrying anything beyond the version, lock and changelog.
        {"paths": [*BUMP_FILES, "app/handler.py"]},
        {"paths": [*BUMP_FILES, "contract/PklProject"]},
        {"paths": ["packages/x/pyproject.toml"]},  # exact paths, not a basename
        {"paths": []},
        # Another bot is not the release bump.
        {"author": RENOVATE, "commit_authors": [RENOVATE]},
        # The bump shape off a bump-version branch.
        {"head_ref": "feature/bump-version"},  # a prefix, not a substring
        {"head_ref": "bump"},
    ],
)
def test_a_version_bump_near_miss_is_reviewed(near_miss):
    assert _kind(**(BUMP_PR | near_miss)) is None


@pytest.mark.parametrize(
    "paths",
    [
        ["README.md"],
        ["docs/setup.md", "docs/images/flow.png", "docs/api/index.html"],
        ["app/README.md", "tests/unit/NOTES.md"],
    ],
)
def test_a_docs_only_pull_request_is_exempt(paths):
    assert _kind(paths=paths) == exempt_mod.DOCS


@pytest.mark.parametrize(
    "paths",
    [
        ["README.md", "app/main.py"],
        ["docs/setup.md", "pyproject.toml"],
        # Prose that steers the reviewer or a coding agent is not docs.
        ["README.md", ".github/connector-reviewer/principles/rp01-counts.md"],
        [".github/connector-reviewer/principles/README.md"],
        ["CLAUDE.md"],
        ["docs/CLAUDE.md"],
        ["app/AGENTS.md"],
        [".claude/skills/x/SKILL.md"],
        [],
    ],
)
def test_a_docs_near_miss_is_reviewed(paths):
    assert _kind(paths=paths) is None


def test_the_exempt_lists_come_from_the_config(tmp_path: Path):
    shipped = load_config(Path(__file__).resolve().parents[2] / "connector-reviewer")
    assert shipped.exempt == exempt_mod.ExemptConfig()  # the file and the code agree
    assert shipped.exempt.dependency_bots == [FLEET, RENOVATE, "dependabot[bot]"]
    assert shipped.exempt.resync_bots == [RESYNC]
    assert shipped.exempt.version_bump_bots == [FLEET, "atlan-ci"]
    assert shipped.exempt.version_bump_files == BUMP_FILES
    assert shipped.exempt.version_bump_updaters == [
        "atlan-connectivity-release-train[bot]"
    ]
    (tmp_path / "config.toml").write_text(
        '[exempt]\ndependency_bots = ["my-bot[bot]"]\ndependency_branches = ["deps/"]\n'
        'resync_bots = []\nbootstrap_managed = ["managed/**"]\nversion_bump_branches = ["release/"]\n'
        'version_bump_bots = ["my-bot[bot]"]\nversion_bump_files = ["VERSION"]\n'
    )
    cfg = load_config(tmp_path).exempt
    mine = {"author": "my-bot[bot]", "commit_authors": ["my-bot[bot]"], "cfg": cfg}
    assert _kind(head_ref="deps/x", **mine) == exempt_mod.DEPENDENCY
    assert (
        _kind(
            author=RENOVATE, head_ref="renovate/x", commit_authors=[RENOVATE], cfg=cfg
        )
        is None
    )
    bump = mine | {"paths": ["VERSION"]}
    assert _kind(head_ref="release/1.2", **bump) == exempt_mod.VERSION_BUMP
    assert _kind(head_ref="bump-version-1", **bump) is None
    assert _kind(**(BUMP_PR | {"cfg": cfg})) is None
    assert exempt_mod.is_managed("managed/a/b.txt", cfg) and not exempt_mod.is_managed(
        "CLAUDE.md", cfg
    )


def _bootstrap_destinations() -> list[str]:
    """Every path bootstrap's registries name, read out of render.py as text
    (the conformance package need not be installed)."""
    import ast  # noqa: PLC0415 - only this guard parses source

    render = (
        Path(__file__).resolve().parents[3]
        / "packages/conformance/conformance/bootstrap/render.py"
    )
    values: dict[str, Any] = {}
    for node in ast.parse(render.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            name, value = node.target.id, node.value
        elif isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            name, value = node.targets[0].id, node.value
        else:
            continue
        try:
            values[name] = ast.literal_eval(value) if value is not None else None
        except ValueError:
            continue  # computed from another registry
    out = [f".github/workflows/{w}" for w in values["MANAGED_WORKFLOWS"]]
    out.append(f".github/workflows/{values['SARIF_UPLOAD_WORKFLOW']}")
    out += list(values["RETIRED_FILES"])
    out += [dest for dest, _ in values["MANAGED_ACTION_FILES"]]
    # The connector-review registries are being retired from bootstrap (FND-5317):
    # read them when they are there, so this guard holds before and after.
    out += [dest for dest, _, _ in values.get("MANAGED_CONNECTOR_REVIEW_FILES") or ()]
    out += list(values.get("RETIRED_CONNECTOR_REVIEW_FILES") or ())
    return out


def test_every_destination_bootstrap_manages_is_covered_by_the_globs():
    """If bootstrap starts writing a file the globs do not cover, a resync pull
    request stops being exempt (and the gate-file facts miss the file). This
    fails first."""
    cfg = load_config(Path(__file__).resolve().parents[2] / "connector-reviewer").exempt
    destinations = _bootstrap_destinations()
    # The registries were really read. 25 is what is left once FND-5317 retires
    # the connector-review registries (31 before), so the floor sits below it.
    assert len(destinations) >= 20
    missing = [d for d in destinations if not exempt_mod.is_managed(d, cfg)]
    assert not missing, (
        f"bootstrap manages these, but [exempt] bootstrap_managed does not cover them: {missing}"
    )
    # The single files command.py writes by name.
    for single in (
        ".github/workflows/tests.yaml",
        ".github/ci-system-deps.txt",
        ".claude/settings.json",
        "CLAUDE.md",
        "renovate.json",
        ".gitignore",
        "contract_schema.lock.json",
    ):
        assert exempt_mod.is_managed(single, cfg), single
    # And the globs do not swallow what is the app's own.
    for own in (
        ".github/workflows/nightly.yaml",
        ".github/scripts/my_tool.py",
        "app/main.py",
        "pyproject.toml",
        "Dockerfile",
        ".github/connector-reviewer/principles/rp01-x.md",
    ):
        assert not exempt_mod.is_managed(own, cfg), own


def _docs_pr() -> Any:
    diff = (
        "diff --git a/README.md b/README.md\n--- a/README.md\n+++ b/README.md\n"
        "@@ -1 +1 @@\n-old\n+new\n"
    )
    return fake_github(diffs={("b0", "h1"): diff}, files={("README.md", "h1"): "new\n"})


def test_an_exempt_pull_request_costs_no_model_call_and_is_green(repo: Path):
    gh = _docs_pr()
    script = Script()
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(script),
    )
    assert res.action == "exempt" and res.mode == "exempt"
    assert script.requests == [] and script.approach_requests == []
    assert gh.statuses == [
        {
            "sha": "h1",
            "state": "success",
            "description": "exempt: docs only",
            "url": "https://github.test/c/1",
        }
    ]
    body = gh.comments[0]["body"]
    assert "✅ **Exempt: docs only** — all 1 changed file(s) are Markdown" in body
    assert (
        "It was not reviewed." in body and "`/review force` to review it anyway" in body
    )
    assert "Ready to merge" not in body
    st = decode_state(body)
    assert st.exempt["class"] == "docs only" and st.exempt["head"] == "h1"
    assert (st.round, st.reviewed_head) == (0, "")  # nothing was reviewed
    # Asked again: still exempt, still no model call, and the verdict goes to the bottom.
    run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(script),
    )
    assert script.requests == [] and "not reviewed · exempt: docs only" in gh.posted[-1]


def _bump_pr() -> Any:
    diff = (
        "diff --git a/pyproject.toml b/pyproject.toml\n--- a/pyproject.toml\n"
        '+++ b/pyproject.toml\n@@ -1 +1 @@\n-version = "1.2.2"\n+version = "1.2.3"\n'
        "diff --git a/CHANGELOG.md b/CHANGELOG.md\n--- a/CHANGELOG.md\n"
        "+++ b/CHANGELOG.md\n@@ -1 +1,2 @@\n+## 1.2.3\n # Changelog\n"
    )
    gh = fake_github(
        diffs={("b0", "h1"): diff},
        files={
            ("pyproject.toml", "h1"): 'version = "1.2.3"\n',
            ("CHANGELOG.md", "h1"): "## 1.2.3\n# Changelog\n",
        },
    )
    gh.author, gh.head_ref, gh.commit_authors = FLEET, "bump-version-main", ["atlan-ci"]
    return gh


def test_a_version_bump_summary_reminds_that_it_needs_gate_check(repo: Path):
    gh = _bump_pr()
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(Script()),
    )
    assert res.action == "exempt"
    assert gh.statuses[-1]["description"] == "exempt: version bump"
    assert "It still needs `/gate-check` before it can merge." in gh.comments[0]["body"]


def test_force_reviews_an_exempt_pull_request_and_it_is_never_exempt_again(repo: Path):
    # A dependency bot's pull request: exempt with the code DIFF, so the forced
    # review has something to find.
    gh = fake_github()
    gh.author, gh.head_ref, gh.commit_authors = RENOVATE, "renovate/x", [RENOVATE]
    cfg = cfg_for(repo)
    first = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg,
        principles=principles_of(repo),
        client_factory=_factory(Script()),
    )
    assert first.action == "exempt"
    forced = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg,
        principles=principles_of(repo),
        client_factory=_factory(_review_script()),
        force=True,
    )
    assert forced.action == "reviewed" and state_of(forced).exempt == {}
    assert gh.statuses[-1]["state"] == "failure"  # the forced review found something
    assert "Exempt" not in gh.comments[0]["body"]
    # A plain `/review` afterwards must not turn that back into "exempt".
    again = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg,
        principles=principles_of(repo),
        client_factory=_factory(Script()),
    )
    assert again.action == "skipped" and gh.statuses[-1]["state"] == "failure"


def test_commit_authors_that_cannot_be_read_are_never_exempt(repo: Path):
    gh = fake_github()
    gh.author, gh.head_ref = RENOVATE, "renovate/x"
    gh.commit_authors = [RENOVATE]
    cfg = cfg_for(repo)
    pr = gh.pr(1)
    assert review_mod.exemption(gh, 1, pr, DIFF, cfg) is not None
    # GitHub lists fewer commits than the pull request has (its 250 cap).
    assert review_mod.exemption(gh, 1, pr | {"commits": 300}, DIFF, cfg) is None

    def broken(n):
        raise GitHubError("GET /pulls/1/commits: HTTP 502")

    gh.pr_commit_authors = broken
    assert review_mod.exemption(gh, 1, pr, DIFF, cfg) is None


def test_the_client_lists_every_commits_author_login():
    def transport(method, path: str, body, accept):
        page = int(path.rsplit("page=", 1)[1])
        full = [{"author": {"login": "renovate[bot]"}}] * 100
        tail = [{"author": None}, {"author": {"login": "dev"}}, {}]
        return 200, json.dumps(full if page == 1 else tail)

    authors = GitHub("o/r", token="t", transport=transport).pr_commit_authors(7)
    assert len(authors) == 103 and authors[-3:] == ["", "dev", ""]


# ---- a change made only of deletions is reviewed (FND-5314) --------------------------------------


# The live case: a PR that only removed the engine dispose before each retry
# was skipped ("no added lines"), made 0 model calls and went green.
CLIENT_V1 = """\
class Client:
    async def run(self, query):
        for attempt in range(3):
            if self.engine:
                await self.engine.dispose()
            try:
                return await self._execute(query)
            except OSError:
                continue
"""
CLIENT_V2 = CLIENT_V1.replace(
    "            if self.engine:\n                await self.engine.dispose()\n", ""
)
REMOVED_DISPOSE = (
    "            if self.engine:\n                await self.engine.dispose()"
)


def _dispose_finding(evidence: str = REMOVED_DISPOSE) -> dict[str, Any]:
    return chained(_dispose_comment(evidence))


def _dispose_comment(evidence: str) -> dict[str, Any]:
    return {
        "path": "app/client.py",
        "existing_code": evidence,
        "severity": "high",
        "category": "bug",
        "title": "Retries no longer dispose the engine",
        "content": "A failed attempt leaves a broken pooled connection in the engine, "
        "so every retry reuses it and fails the same way.",
        "suggestion_code": REMOVED_DISPOSE,
    }


def _script_with(comment: dict[str, Any]) -> Script:
    return Script(
        response(
            [
                tool_call("code_comment", {"comments": [comment]}),
                tool_call("task_done", {"state": "DONE"}, 1),
            ]
        ),
        response([tool_call("approve_all_comments", {})]),
    )


def _deletion_repo(repo: Path) -> Any:
    """The fixture repo at the base (the engine disposed before each retry), and
    a PR that only removes the dispose."""
    (repo / "app" / "client.py").write_text(CLIENT_V1)
    return fake_github(
        diffs={("b0", "h1"): DISPOSE_DIFF},
        files={("app/client.py", "h1"): CLIENT_V2},
    )


def test_a_deletion_is_anchored_at_its_border_and_counts_as_changed():
    [fd] = parse_unified_diff(DISPOSE_DIFF)
    assert fd.added_lines == set()
    assert fd.deletion_sites == {3, 4}  # the lines either side of the removal
    assert fd.changed_lines == {3}  # attributed to the line before it
    # Removed code, quoted plainly, with its marker or as rendered to the
    # model, is placed at the line the deletion is attributed to.
    assert anchor(fd, REMOVED_DISPOSE) == (3, 3)
    assert anchor(fd, "-                await self.engine.dispose()") == (3, 3)
    rendered = (
        "      -            if self.engine:\n"
        "      -                await self.engine.dispose()"
    )
    assert anchor(fd, rendered) == (3, 3)
    # Context and removed lines quoted together match the LEFT side.
    assert anchor(fd, "for attempt in range(3):\n    if self.engine:") == (3, 3)
    # Context at the border is placed where it is.
    assert anchor(fd, "            try:") == (4, 4)
    assert in_removed_lines(fd, "await self.engine.dispose()")
    assert not in_removed_lines(fd, "            try:")
    # A unary minus is code, not a diff marker.
    assert anchor(fd, "      x = -1") is None


def test_quoted_removed_code_beats_the_same_text_left_as_context_elsewhere():
    """The removed text can also survive elsewhere in the diff (a second
    dispose in another method): the quote is about the removal."""
    two_hunks = DISPOSE_DIFF + (
        "@@ -40,4 +38,4 @@\n"
        "     async def close(self):\n"
        "-        pass\n"
        "+        self.closed = True\n"
        "         if self.engine:\n"
        "             await self.engine.dispose()\n"
    )
    [fd] = parse_unified_diff(two_hunks)
    assert anchor(fd, "await self.engine.dispose()") == (3, 3)


def test_a_replaced_line_is_not_a_deletion_and_its_neighbours_stay_unchanged(
    repo: Path,
):
    """Only a pure deletion widens what counts as changed: in an ordinary edit
    the added lines mark the change, and the context line before it is still
    unchanged code (capped at low), as it was before FND-5314."""
    ws, bundle = _ws(repo)
    [fd] = bundle.files
    assert fd.deletion_sites == set()
    assert fd.changed_lines == fd.added_lines
    # The old side of a replacement is placed on the line that replaced it.
    assert anchor(fd, "    return client.get(key)") == (3, 3)
    old_side = agent_mod.place(
        ws, bundle, {**COMMENT, "existing_code": "    return client.get(key)"}
    )
    assert old_side is not None and (old_side.line, old_side.scope) == (3, "changed")
    docstring = agent_mod.place(
        ws, bundle, {**COMMENT, "existing_code": '    """Fetch one object."""'}
    )
    assert docstring is not None
    assert (docstring.line, docstring.scope) == (2, "unchanged")


@pytest.mark.parametrize(
    ("evidence", "line"),
    [
        (REMOVED_DISPOSE, 3),
        # The removed lines with their diff marker, as the model may copy them.
        (
            "-            if self.engine:\n-                await self.engine.dispose()",
            3,
        ),
        # The context right after the removal.
        ("            try:\n                return await self._execute(query)", 4),
    ],
)
def test_a_pr_that_only_removes_lines_is_reviewed_and_its_finding_blocks(
    repo: Path, capsys: pytest.CaptureFixture[str], evidence: str, line: int
):
    gh = _deletion_repo(repo)
    script = _script_with(_dispose_finding(evidence))
    capsys.readouterr()
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(script),
    )
    log = capsys.readouterr().err
    assert "app/client.py" not in dict(res.skipped_files)
    assert "selected  app/client.py (modified, +0/-2)" in log
    assert "no bundles" not in log
    msg = script.requests[0]["messages"][2]["content"]
    assert '<file path="app/client.py">' in msg
    assert "-                await self.engine.dispose()" in msg
    # The function that only lost lines is a changed function.
    assert 'name="Client.run"' in msg
    # The approach check runs: there is something to review.
    assert len(script.approach_requests) == 1
    [f] = state_of(res).findings
    assert (f.path, f.line, f.scope, f.severity) == (
        "app/client.py",
        line,
        "changed",
        "high",
    )
    assert gh.statuses[-1]["state"] == "failure"
    assert "1 blocking" in gh.statuses[-1]["description"]


def test_a_finding_on_removed_code_survives_an_unrelated_push_and_goes_to_verify(
    repo: Path,
):
    """Its quote is absent at the head by design, so "the quoted code is gone"
    must not close it for free: verify judges it, told why the code is absent."""
    gh = _deletion_repo(repo)
    gh.diffs[("b0", "h1")] = DISPOSE_DIFF + DIFF
    gh.files[("app/storage/fetch.py", "h1")] = SRC_V2
    first = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(_script_with(_dispose_finding())),
    )
    [f] = state_of(first).findings
    gh.head = "h2"
    gh.diffs[("h1", "h2")] = _udiff(
        "app/storage/fetch.py",
        [
            "     return data.decode()",
            "+",
            "+def fetch_many(client, keys):",
            "+    return {k: fetch(client, k) for k in keys}",
        ],
        old=4,
        new=4,
    )
    gh.diffs[("b0", "h2")] = DISPOSE_DIFF + DIFF
    gh.files[("app/client.py", "h2")] = CLIENT_V2
    gh.files[("app/storage/fetch.py", "h2")] = SRC_V2_NEXT
    script = Script(
        response([tool_call("verdicts", {"items": [{"id": f.id, "status": "open"}]})])
    )

    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(script),
    )

    assert res.mode == "incremental"
    assert f.id not in res.resolved_free
    (verify,) = _verify_requests(script)
    assert review_mod.REMOVED_NOTE in verify
    assert [g.status for g in state_of(res).findings] == ["open"]
    assert gh.statuses[-1]["state"] == "failure"


def _tag(text: str, tag: str) -> str:
    return text.split(f"<{tag}>\n", 1)[1].split(f"\n</{tag}>", 1)[0]


def test_recheck_of_a_finding_on_removed_code_is_not_told_it_is_gone(repo: Path):
    """`/review recheck` said "the quoted code is not in this file any more" of
    code the PR removes, which reads as fixed. It is told what verify is told:
    the code is removed by this PR, and its absence is not a fix."""
    gh = _deletion_repo(repo)
    gh.files[("app/client.py", "b0")] = CLIENT_V1
    first = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(_script_with(_dispose_finding())),
    )
    [f] = state_of(first).findings
    res, script = _recheck(
        gh, repo, [f.id], "", Script(_verdict(f.id, "open", "still"))
    )
    user = script.requests[0]["messages"][1]["content"]
    code_now = _tag(user, "code_now")
    assert code_now.startswith(
        f"{review_mod.REMOVED_NOTE}; the site it was removed from, as it is now:)\n"
    )
    assert "for attempt in range(3):" in code_now
    assert "not in this file any more" not in user
    assert "no longer in" not in user
    assert (
        "- present on merge base: the quoted code is in app/client.py, and this "
        "PR removes it: its absence at the PR head is not a fix"
    ) in user
    assert "await self.engine.dispose()" in _tag(user, "at_merge_base")
    assert res.resolved_verified == [] and res.resolved_free == []


API_BASE = "def old_api(x):\n    return x\n\n\ndef keep():\n    return 1\n"
API_HEAD = "def new_api(x):\n    return x * 2\n\n\ndef keep():\n    return 1\n"
API_DIFF = _udiff(
    "app/api.py",
    [
        "-def old_api(x):",
        "-    return x",
        "+def new_api(x):",
        "+    return x * 2",
        " ",
        " ",
        " def keep():",
    ],
)


def _removed_evidence(diff: str, head: dict[str, str], quote: str, base: str) -> Any:
    [fd] = parse_unified_diff(diff)
    ws = Workspace(
        root=Path("/nonexistent"),
        head_text=head,
        diffs={fd.path: fd},
        index=build_index(Path("/nonexistent"), overrides=head),
    )
    f = Finding(fd.path, 1, "high", "bug", "t", "b", quote, compatibility=True)
    added = review_mod.baseline.PRAdditions(symbols={"app/api.py": ["new_api"]})
    return review_mod.recheck_evidence(ws, f, added, lambda p: base)


def test_recheck_of_removed_code_never_resolves_on_the_symbol_beside_it():
    """The removal site sits in `new_api`, which the PR adds. That symbol is a
    neighbour of the removed code, not its subject: a compatibility claim about
    removing `old_api` must not resolve as "absent on merge base"."""
    ev = _removed_evidence(
        API_DIFF, {"app/api.py": API_HEAD}, "def old_api(x):\n    return x", API_BASE
    )
    assert not ev.absent_on_merge_base
    assert ev.facts[0].startswith("present on merge base: the quoted code is in")
    assert not any("new_api" in x for x in ev.facts)
    assert ev.code_now.startswith(review_mod.REMOVED_NOTE)
    assert "def old_api(x):" in ev.at_merge_base


def test_recheck_of_removed_code_ignores_a_copy_the_pr_adds():
    """`return x` is deleted with `old_api` and re-added inside the new
    `new_api`. That copy is new code, not the quote surviving: the finding
    stays about the removal and never resolves as absent on the merge base."""
    head = "def new_api(x):\n    return x\n\n\ndef keep():\n    return 1\n"
    diff = _udiff(
        "app/api.py",
        [
            "-def old_api(x):",
            "-    return x",
            "+def new_api(x):",
            "+    return x",
            " ",
            " ",
            " def keep():",
        ],
    )
    ev = _removed_evidence(diff, {"app/api.py": head}, "    return x", API_BASE)
    assert not ev.absent_on_merge_base
    assert ev.code_now.startswith(review_mod.REMOVED_NOTE)
    assert not any("new_api" in x for x in ev.facts)


def test_recheck_of_code_in_a_deleted_file_says_the_file_is_deleted():
    ev = _removed_evidence(
        LEGACY_DIFF,
        {},
        "def legacy_token(user):",
        "def legacy_token(user):\n    return sign(user, ttl=60)\n",
    )
    assert ev.code_now == f"{review_mod.REMOVED_NOTE}; the PR deletes the whole file)"
    assert not ev.absent_on_merge_base
    assert "not in this file any more" not in ev.code_now


LEGACY_DIFF = _udiff(
    "app/auth/legacy.py",
    ["-def legacy_token(user):", "-    return sign(user, ttl=60)"],
    status="deleted",
)


def test_a_deleted_source_file_is_reviewed_and_its_finding_blocks(repo: Path):
    """A file deleted whole has no PR-head line, so its finding is reported in
    the summary (line 0), as a change, not as unchanged code."""
    (repo / "app" / "auth").mkdir()
    (repo / "app" / "auth" / "legacy.py").write_text(
        "def legacy_token(user):\n    return sign(user, ttl=60)\n"
    )
    gh = fake_github(diffs={("b0", "h1"): LEGACY_DIFF})
    script = _script_with(
        chained(
            {
                "path": "app/auth/legacy.py",
                "existing_code": "def legacy_token(user):",
                "severity": "high",
                "category": "bug",
                "title": "legacy_token is deleted while app/auth/login.py still imports it",
                "content": "Every login raises ImportError at import time.",
            }
        )
    )
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(script),
    )
    assert "app/auth/legacy.py" not in dict(res.skipped_files)
    msg = script.requests[0]["messages"][2]["content"]
    assert "-def legacy_token(user):" in msg
    [f] = state_of(res).findings
    assert (f.line, f.scope, f.severity) == (0, "changed", "high")
    assert gh.statuses[-1]["state"] == "failure"
    assert "legacy_token is deleted" in gh.comments[0]["body"]


def test_selection_reviews_deletions_and_keeps_every_skip_it_had_a_reason_for():
    lock_only_removes = (
        "diff --git a/uv.lock b/uv.lock\n--- a/uv.lock\n+++ b/uv.lock\n"
        "@@ -1,2 +1,1 @@\n a\n-b\n"
    )
    generated = _udiff("app/generated/models.py", ["-X = 1"], status="deleted")
    secret = _udiff(".env", [" A=1", "-B=2"])
    renamed_secret = (
        "diff --git a/.env b/app/settings.py\nrename from .env\n"
        "rename to app/settings.py\n--- a/.env\n+++ b/app/settings.py\n"
        "@@ -1,2 +1,1 @@\n A=1\n-B=2\n"
    )
    deleted_test = _udiff(
        "tests/unit/test_gone.py", ["-def test_gone():"], status="deleted"
    )
    pure_rename = (
        "diff --git a/app/a.py b/app/b.py\nsimilarity index 100%\n"
        "rename from app/a.py\nrename to app/b.py\n"
    )
    sel = select_files(
        parse_unified_diff(
            DISPOSE_DIFF
            + LEGACY_DIFF
            + lock_only_removes
            + generated
            + secret
            + renamed_secret
            + deleted_test
            + pure_rename
        )
    )
    assert [f.path for f in sel.reviewed] == ["app/client.py", "app/auth/legacy.py"]
    assert dict(sel.skipped) == {
        "uv.lock": "excluded by pattern",
        "app/generated/models.py": "excluded by pattern",
        ".env": "may hold secrets: not sent to the model",
        "app/settings.py": "may hold secrets: not sent to the model",
        "tests/unit/test_gone.py": "deletion only",
        "app/b.py": "no line changed",
    }


def test_a_deleted_file_too_large_to_read_is_unread_source():
    """FND-5647 reverses FND-5314 here: a large deleted module was skipped and
    passed as read, though its removed lines may be a guard or a check nobody
    saw. It is unread now; `/review large-files` reads one of up to 6,000 lines,
    so a waive is not the only way past it."""
    sel = select_files(parse_unified_diff(LEGACY_DIFF), max_changed_lines_per_file=1)
    reason = "deleted, 2 lines: too large to line-review"
    assert sel.skipped == [("app/auth/legacy.py", reason)]
    assert review_mod.unread_skips(sel.skipped) == [("app/auth/legacy.py", reason)]
    assert review_mod._large_files_can_read(reason)
    assert not review_mod._large_files_can_read(
        "deleted, 6001 lines: too large to line-review"
    )
    # A modified file over the cap is still unread source.
    big = select_files(parse_unified_diff(DISPOSE_DIFF), max_changed_lines_per_file=1)
    assert review_mod.unread_skips(big.skipped) == [
        ("app/client.py", "over 1 changed lines")
    ]


def test_a_hunk_that_only_removes_imports_is_not_mechanical():
    """Removing an import can drop a re-export or a registration done on import."""
    removed = _udiff(
        "app/handlers/__init__.py",
        [" import os", "-from app.handlers.s3 import register  # noqa: F401", " X = 1"],
    )
    t = triage(parse_unified_diff(removed), {}, {})
    assert [f.path for f in t.reviewed] == ["app/handlers/__init__.py"]
    assert t.mechanical == {}
    # An import swapped for another module changes which code runs (FND-5316);
    # the same imports regrouped are still proven mechanical.
    swapped = _udiff("app/x.py", ["-import os", "+import sys"])
    t = triage(parse_unified_diff(swapped), {}, {})
    assert [f.path for f in t.reviewed] == ["app/x.py"]
    regrouped = _udiff("app/x.py", ["-import os", "-import sys", "+import os, sys"])
    t = triage(parse_unified_diff(regrouped), {}, {})
    assert t.reviewed == [] and t.mechanical == {"imports only": ["app/x.py"]}
