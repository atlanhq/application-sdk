"""lens: triage of mechanical changes, and changes made only of deletions."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from _lens_fixtures import *  # noqa: F403 - pytest collects the shared fixtures from here
from _lens_support import (
    _GET_X_DEF,
    _GET_X_NEW,
    _GET_X_OLD,
    COMMENT,
    DIFF,
    SRC_V2,
    SRC_V2_NEXT,
    Script,
    _any_github,
    _factory,
    _file_diff,
    _recheck,
    _verdict,
    _verify_requests,
    _ws,
    cfg_for,
    fake_github,
    response,
    state_of,
    tool_call,
)
from lens import agent as agent_mod
from lens import review as review_mod
from lens.findings import Finding
from lens.review import (
    run,
)
from lens.rules import RuleSet, load_rules
from lens.tools import (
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


def test_a_file_with_a_reviewed_rest_is_not_called_withheld(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    """FND-5640, ported from connector-reviewer (FND-5316): triage notes a
    reason per HUNK, so a file whose import hunk was set aside and whose real
    change was reviewed is in `mechanical` but was sent. The summary's box
    ("not sent to the model"), the run report and the scope trace count only
    `Triage.withheld()`, the files with nothing left to review."""
    from lens import report as report_mod  # noqa: PLC0415

    mixed = (
        "diff --git a/application_sdk/mixed.py b/application_sdk/mixed.py\n"
        "--- a/application_sdk/mixed.py\n+++ b/application_sdk/mixed.py\n"
        "@@ -1,1 +1,1 @@\n-import os\n+import os, sys\n"
        "@@ -10,1 +10,1 @@\n-    return a\n+    return a / b\n"
    )
    imports = _file_diff(
        "application_sdk/imports.py", ["import os"], ["import os, sys"]
    )
    gh = fake_github()
    gh.diffs[("b0", "h1")] = mixed + imports
    script = Script()
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=load_rules(repo / ".github" / "lens"),
        client_factory=_factory(script),
    )
    # The mixed file's real hunk is sent to the model.
    assert any("return a / b" in json.dumps(r) for r in script.requests)
    assert res.triage.withheld() == {"imports only": ["application_sdk/imports.py"]}
    assert res.triage.summary_lines() == ["imports only: 1 file(s)"]
    body = gh.comments[0]["body"]
    assert "<details><summary>1 file(s) with mechanical changes" in body
    rep = report_mod.write(res, 1, str(tmp_path / "run.json"), None)
    assert rep["triage"]["mechanical"] == {"imports only": 1}
    log = capsys.readouterr().err
    assert "mechanical, not sent (imports only): application_sdk/imports.py" in log
    assert (
        "mechanical hunks set aside; substantive diff remains (imports only): "
        "application_sdk/mixed.py"
    ) in log


def test_a_library_name_swapped_across_files_is_line_reviewed_not_a_rename():
    """FND-5316: a live review withheld nine files as "mechanical rename" whose
    swaps were `logger.error` -> `logger.warning` and `json` -> `orjson`. Neither
    name is defined in the repository, so neither is a rename: both change
    what the code does, and every hunk goes to the line review. A local
    variable called `error` does not make the method `error` a repo member."""
    logger_swaps = "".join(
        _file_diff(
            f"application_sdk/m{i}.py",
            [f'    logger.error("failed %s", e{i})'],
            [f'    logger.warning("failed %s", e{i})'],
        )
        for i in range(3)
    )
    json_swaps = "".join(
        _file_diff(
            f"application_sdk/j{i}.py",
            [f"    return json.dumps(v{i})"],
            [f"    return orjson.dumps(v{i})"],
        )
        for i in range(3)
    )
    files = parse_unified_diff(logger_swaps + json_swaps)
    # Each file binds `json`/`orjson` by import only, and `error`/`warning` as locals.
    old = {
        **{
            f"application_sdk/m{i}.py": "import logging\nerror = warning = None\nlogger = logging.getLogger()\n"
            f'def f(e{i}):\n    logger.error("failed %s", e{i})\n'
            for i in range(3)
        },
        **{f"application_sdk/j{i}.py": "import json\n" for i in range(3)},
    }
    new = {
        **{
            f"application_sdk/m{i}.py": "import logging\nerror = warning = None\nlogger = logging.getLogger()\n"
            f'def f(e{i}):\n    logger.warning("failed %s", e{i})\n'
            for i in range(3)
        },
        **{f"application_sdk/j{i}.py": "import orjson\n" for i in range(3)},
    }
    t = triage(files, old, new)
    assert sorted(f.path for f in t.reviewed) == sorted(fd.path for fd in files)
    assert t.renames == [] and "mechanical rename" not in t.mechanical


def test_a_swapped_import_module_is_not_imports_only():
    """`import json` -> `import orjson` changes which code runs (FND-5316)."""
    swapped = parse_unified_diff(
        _file_diff("application_sdk/echo.py", ["import json"], ["import orjson"])
    )
    assert [f.path for f in triage(swapped, {}, {}).reviewed] == [
        "application_sdk/echo.py"
    ]
    moved = parse_unified_diff(
        _file_diff(
            "application_sdk/a.py",
            ["from application_sdk.util import f"],
            ["from application_sdk.helpers import f"],
        )
    )
    assert [f.path for f in triage(moved, {}, {}).reviewed] == ["application_sdk/a.py"]


def test_an_import_of_a_module_this_pr_renames_stays_imports_only():
    diff = (
        "diff --git a/application_sdk/util.py b/application_sdk/helpers.py\nsimilarity index 100%\n"
        "rename from application_sdk/util.py\nrename to application_sdk/helpers.py\n"
        + _file_diff(
            "application_sdk/a.py",
            ["from application_sdk.util import f"],
            ["from application_sdk.helpers import f"],
        )
    )
    t = triage(parse_unified_diff(diff), {}, {})
    assert t.reviewed == [] and t.mechanical == {
        "imports only": ["application_sdk/a.py"]
    }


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
            f"application_sdk/m{i}.py",
            [f'    logger.error("failed %s", e{i})'],
            [f'    logger.warning("failed %s", e{i})'],
        )
        for i in range(3)
    ) + _file_diff("application_sdk/levels.py", ["def error():"], ["def warning():"])
    old = {"application_sdk/levels.py": "def error():\n    return 1\n"}
    new = {"application_sdk/levels.py": "def warning():\n    return 1\n"}
    t = triage(parse_unified_diff(calls), old, new)
    assert sorted(f.path for f in t.reviewed if "/m" in f.path) == [
        "application_sdk/m0.py",
        "application_sdk/m1.py",
        "application_sdk/m2.py",
    ]
    # Through the module that defines it, the same rename is mechanical.
    via_module = "".join(
        _file_diff(
            f"application_sdk/u{i}.py",
            [f"    levels.error({i})"],
            [f"    levels.warning({i})"],
        )
        for i in range(3)
    ) + _file_diff("application_sdk/levels.py", ["def error():"], ["def warning():"])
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
        diff = parse_unified_diff(_file_diff("application_sdk/x.py", [old], [new]))
        assert [f.path for f in triage(diff, {}, {}).reviewed] == [
            "application_sdk/x.py"
        ]
    # A name added to an import list is still imports only.
    added = parse_unified_diff(
        _file_diff("application_sdk/x.py", ["from m import f"], ["from m import f, g"])
    )
    assert triage(added, {}, {}).reviewed == []


def test_a_hundred_file_mechanical_pr_costs_no_review_calls(repo: Path):
    gh = fake_github()
    diff = "".join(
        _file_diff(
            f"application_sdk/m{i}.py", [f"y = get_x({i})"], [f"y = fetch_x({i})"]
        )
        for i in range(100)
    )
    # The renamed function's own definition is in the PR: both names are defined here.
    gh.files[("application_sdk/x_def.py", "b0")] = "def get_x(i):\n    return i\n"
    gh.files[("application_sdk/x_def.py", "h1")] = "def fetch_x(i):\n    return i\n"
    diff = (
        _file_diff("application_sdk/x_def.py", ["def get_x(i):"], ["def fetch_x(i):"])
        + diff
    )
    gh.diffs[("b0", "h1")] = diff
    script = Script()
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=RuleSet([], {}),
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


# ---- a change made only of deletions is reviewed (FND-5314) --------------------------------------


def _one_hunk(
    path: str, lines: list[str], *, old: int = 1, new: int = 1, status: str = ""
) -> str:
    """A one-hunk diff of `path`; each line keeps its own +, - or space marker."""
    olen = sum(1 for x in lines if x[:1] in "- ")
    nlen = sum(1 for x in lines if x[:1] in "+ ")
    head = f"diff --git a/{path} b/{path}\n"
    if status == "deleted":
        head += "deleted file mode 100644\n"
    head += f"--- a/{path}\n+++ b/{path}\n@@ -{old},{olen} +{new},{nlen} @@\n"
    return head + "\n".join(lines) + "\n"


# The live case: a PR that only removed the engine dispose before each retry
# was skipped ("no added lines"), made 0 model calls and went green.
CLIENT_PATH = "application_sdk/client.py"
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
DISPOSE_DIFF = _one_hunk(
    CLIENT_PATH,
    [
        " class Client:",
        "     async def run(self, query):",
        "         for attempt in range(3):",
        "-            if self.engine:",
        "-                await self.engine.dispose()",
        "             try:",
        "                 return await self._execute(query)",
        "             except OSError:",
    ],
)
REMOVED_DISPOSE = (
    "            if self.engine:\n                await self.engine.dispose()"
)


def _dispose_finding(evidence: str = REMOVED_DISPOSE) -> dict[str, Any]:
    return {
        "path": CLIENT_PATH,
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
    (repo / CLIENT_PATH).write_text(CLIENT_V1)
    gh = _any_github()
    gh.diffs = {("b0", "h1"): DISPOSE_DIFF}
    gh.files = {(CLIENT_PATH, "h1"): CLIENT_V2}
    return gh


def _rules(repo: Path) -> RuleSet:
    return load_rules(repo / ".github" / "lens")


def test_a_deletion_is_anchored_at_its_border_and_counts_as_changed():
    [fd] = parse_unified_diff(DISPOSE_DIFF)
    assert fd.added_lines == set()
    assert fd.deletion_sites == {3, 4}  # the lines either side of the removal
    assert fd.changed_lines == {3}  # attributed to the line before it
    assert anchor(fd, REMOVED_DISPOSE) == (3, 3)
    assert anchor(fd, "-                await self.engine.dispose()") == (3, 3)
    rendered = (
        "      -            if self.engine:\n"
        "      -                await self.engine.dispose()"
    )
    assert anchor(fd, rendered) == (3, 3)
    assert anchor(fd, "for attempt in range(3):\n    if self.engine:") == (3, 3)
    assert anchor(fd, "            try:") == (4, 4)
    assert in_removed_lines(fd, "await self.engine.dispose()")
    assert not in_removed_lines(fd, "            try:")
    assert anchor(fd, "      x = -1") is None  # a unary minus is code


def test_quoted_removed_code_beats_the_same_text_left_as_context_elsewhere():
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
        (
            "-            if self.engine:\n-                await self.engine.dispose()",
            3,
        ),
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
        rules=_rules(repo),
        client_factory=_factory(script),
    )
    log = capsys.readouterr().err
    assert CLIENT_PATH not in dict(res.skipped_files)
    assert f"selected  {CLIENT_PATH} (modified, +0/-2)" in log
    assert "no bundles" not in log
    msg = script.requests[0]["messages"][2]["content"]
    assert f'<file path="{CLIENT_PATH}">' in msg
    assert "-                await self.engine.dispose()" in msg
    assert 'name="Client.run"' in msg  # a function that only lost lines changed
    assert len(script.approach_requests) == 1
    assert res.state is not None
    [f] = state_of(res).findings
    assert (f.path, f.line, f.scope, f.severity) == (
        CLIENT_PATH,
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
    gh.files[("application_sdk/storage/fetch.py", "h1")] = SRC_V2
    first = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=_rules(repo),
        client_factory=_factory(_script_with(_dispose_finding())),
    )
    assert first.state is not None
    [f] = state_of(first).findings
    gh.head = "h2"
    gh.diffs[("h1", "h2")] = _one_hunk(
        "application_sdk/storage/fetch.py",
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
    gh.files[(CLIENT_PATH, "h2")] = CLIENT_V2
    gh.files[("application_sdk/storage/fetch.py", "h2")] = SRC_V2_NEXT
    script = Script(
        response([tool_call("verdicts", {"items": [{"id": f.id, "status": "open"}]})])
    )

    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=_rules(repo),
        client_factory=_factory(script),
    )

    assert res.mode == "incremental"
    assert f.id not in res.resolved_free
    (verify,) = _verify_requests(script)
    assert review_mod.REMOVED_NOTE in verify
    assert res.state is not None
    assert [g.status for g in state_of(res).findings] == ["open"]
    assert gh.statuses[-1]["state"] == "failure"


def _tag(text: str, tag: str) -> str:
    return text.split(f"<{tag}>\n", 1)[1].split(f"\n</{tag}>", 1)[0]


def test_recheck_of_a_finding_on_removed_code_is_not_told_it_is_gone(repo: Path):
    """`/lens recheck` said "the quoted code is not in this file any more" of
    code the PR removes, which reads as fixed. It is told what verify is told:
    the code is removed by this PR, and its absence is not a fix."""
    gh = _deletion_repo(repo)
    gh.files[(CLIENT_PATH, "b0")] = CLIENT_V1
    first = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=_rules(repo),
        client_factory=_factory(_script_with(_dispose_finding())),
    )
    assert first.state is not None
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
        f"- present on merge base: the quoted code is in {CLIENT_PATH}, and this "
        "PR removes it: its absence at the PR head is not a fix"
    ) in user
    assert "await self.engine.dispose()" in _tag(user, "at_merge_base")
    assert res.resolved_verified == [] and res.resolved_free == []


API_PATH = "application_sdk/api.py"
API_BASE = "def old_api(x):\n    return x\n\n\ndef keep():\n    return 1\n"
API_HEAD = "def new_api(x):\n    return x * 2\n\n\ndef keep():\n    return 1\n"
API_DIFF = _one_hunk(
    API_PATH,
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
    added = review_mod.baseline.PRAdditions(symbols={API_PATH: ["new_api"]})
    return review_mod.recheck_evidence(ws, f, added, lambda p: base, "")


def test_recheck_of_removed_code_never_resolves_on_the_symbol_beside_it():
    """The removal site sits in `new_api`, which the PR adds. That symbol is a
    neighbour of the removed code, not its subject: a compatibility claim about
    removing `old_api` must not resolve as "absent on merge base", and the
    privacy fact names the module only."""
    ev = _removed_evidence(
        API_DIFF, {API_PATH: API_HEAD}, "def old_api(x):\n    return x", API_BASE
    )
    assert not ev.absent_on_merge_base
    assert ev.facts[0].startswith("present on merge base: the quoted code is in")
    assert not any("new_api" in x for x in ev.facts)
    assert "public: module application_sdk.api" in ev.facts
    assert ev.code_now.startswith(review_mod.REMOVED_NOTE)
    assert "def old_api(x):" in ev.at_merge_base


def test_recheck_of_removed_code_ignores_a_copy_the_pr_adds():
    """`return x` is deleted with `old_api` and re-added inside the new
    `new_api`. That copy is new code, not the quote surviving: the finding
    stays about the removal and never resolves as absent on the merge base."""
    head = "def new_api(x):\n    return x\n\n\ndef keep():\n    return 1\n"
    diff = _one_hunk(
        API_PATH,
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
    ev = _removed_evidence(diff, {API_PATH: head}, "    return x", API_BASE)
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


LEGACY_PATH = "application_sdk/auth/legacy.py"
LEGACY_DIFF = _one_hunk(
    LEGACY_PATH,
    ["-def legacy_token(user):", "-    return sign(user, ttl=60)"],
    status="deleted",
)


def test_a_deleted_source_file_is_reviewed_and_its_finding_blocks(repo: Path):
    """A file deleted whole has no PR-head line, so its finding is reported in
    the summary (line 0), as a change, not as unchanged code."""
    (repo / "application_sdk" / "auth").mkdir()
    (repo / LEGACY_PATH).write_text(
        "def legacy_token(user):\n    return sign(user, ttl=60)\n"
    )
    gh = _any_github()
    gh.diffs = {("b0", "h1"): LEGACY_DIFF}
    script = _script_with(
        {
            "path": LEGACY_PATH,
            "existing_code": "def legacy_token(user):",
            "severity": "high",
            "category": "bug",
            "title": "legacy_token is deleted while auth/login.py still imports it",
            "content": "Every login raises ImportError at import time.",
        }
    )
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=_rules(repo),
        client_factory=_factory(script),
    )
    assert LEGACY_PATH not in dict(res.skipped_files)
    msg = script.requests[0]["messages"][2]["content"]
    assert "-def legacy_token(user):" in msg
    assert res.state is not None
    [f] = state_of(res).findings
    assert (f.line, f.scope, f.severity) == (0, "changed", "high")
    assert gh.statuses[-1]["state"] == "failure"
    assert "legacy_token is deleted" in gh.comments[0]["body"]


def test_selection_reviews_deletions_and_keeps_every_skip_it_had_a_reason_for():
    """Lens does not filter secret paths in general yet, so a deletion-only
    change to one, never sent to the model before, still is not."""
    lock_only_removes = (
        "diff --git a/uv.lock b/uv.lock\n--- a/uv.lock\n+++ b/uv.lock\n"
        "@@ -1,2 +1,1 @@\n a\n-b\n"
    )
    generated = _one_hunk(
        "application_sdk/generated/models.py", ["-X = 1"], status="deleted"
    )
    secret = _one_hunk(".env", [" A=1", "-B=2"])
    deleted_secret = _one_hunk("deploy/.env.prod", ["-B=2"], status="deleted")
    renamed_secret = (
        "diff --git a/.env b/application_sdk/settings.py\nrename from .env\n"
        "rename to application_sdk/settings.py\n--- a/.env\n"
        "+++ b/application_sdk/settings.py\n@@ -1,2 +1,1 @@\n A=1\n-B=2\n"
    )
    deleted_test = _one_hunk(
        "tests/unit/test_gone.py", ["-def test_gone():"], status="deleted"
    )
    pure_rename = (
        "diff --git a/application_sdk/a.py b/application_sdk/b.py\n"
        "similarity index 100%\n"
        "rename from application_sdk/a.py\nrename to application_sdk/b.py\n"
    )
    sel = select_files(
        parse_unified_diff(
            DISPOSE_DIFF
            + LEGACY_DIFF
            + lock_only_removes
            + generated
            + secret
            + deleted_secret
            + renamed_secret
            + deleted_test
            + pure_rename
        )
    )
    assert [f.path for f in sel.reviewed] == [CLIENT_PATH, LEGACY_PATH]
    secret_skip = "may hold secrets: not sent to the model"
    assert dict(sel.skipped) == {
        "uv.lock": "excluded by pattern",
        "application_sdk/generated/models.py": "excluded by pattern",
        ".env": secret_skip,
        "deploy/.env.prod": secret_skip,
        "application_sdk/settings.py": secret_skip,
        "tests/unit/test_gone.py": "deletion only",
        "application_sdk/b.py": "no line changed",
    }


def test_a_deleted_file_too_large_to_read_is_skipped():
    sel = select_files(parse_unified_diff(LEGACY_DIFF), max_changed_lines_per_file=1)
    assert sel.skipped == [(LEGACY_PATH, "deleted, 2 lines: too large to line-review")]
    big = select_files(parse_unified_diff(DISPOSE_DIFF), max_changed_lines_per_file=1)
    assert big.skipped == [(CLIENT_PATH, "over 1 changed lines")]


def test_a_hunk_that_only_removes_imports_is_not_mechanical():
    """Removing an import can drop a re-export or a registration done on import."""
    removed = _one_hunk(
        "application_sdk/handlers/__init__.py",
        [
            " import os",
            "-from application_sdk.handlers.s3 import register  # noqa: F401",
            " X = 1",
        ],
    )
    t = triage(parse_unified_diff(removed), {}, {})
    assert [f.path for f in t.reviewed] == ["application_sdk/handlers/__init__.py"]
    assert t.mechanical == {}
    # An import swapped for another module changes which code runs (FND-5316);
    # the same imports regrouped are still proven mechanical.
    swapped = _one_hunk("application_sdk/x.py", ["-import os", "+import sys"])
    t = triage(parse_unified_diff(swapped), {}, {})
    assert [f.path for f in t.reviewed] == ["application_sdk/x.py"]
    regrouped = _one_hunk(
        "application_sdk/x.py", ["-import os", "-import sys", "+import os, sys"]
    )
    t = triage(parse_unified_diff(regrouped), {}, {})
    assert t.reviewed == [] and t.mechanical == {
        "imports only": ["application_sdk/x.py"]
    }
