"""connector-reviewer: the gate-file fact (FND-5325)."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest
from _connector_reviewer_fixtures import *  # noqa: F403 - pytest collects the shared fixtures from here
from _connector_reviewer_support import (
    CHECKS_WF,
    CONFORMANCE_WF,
    DIFF,
    DRIFT,
    GATE_FILES,
    GATE_H1,
    RESYNC,
    SHIM_WF,
    SRC_V2,
    WF_NEW,
    WF_OLD,
    Script,
    _conformance_lock,
    _diff_of,
    _factory,
    _gate_pr,
    _git_checkout,
    _offers,
    _render_result,
    _write_fact,
    cfg_for,
    decode_state,
    principles_of,
    response,
    state_of,
    tool_call,
)
from connector_reviewer import gate as gate_mod
from connector_reviewer import review as review_mod
from connector_reviewer.diff import (
    parse_unified_diff,
)
from connector_reviewer.findings import Finding, PRState
from connector_reviewer.review import (
    RunResult,
    run,
)

GATE_H2 = "b" * 40


def test_gate_ref_names_the_pull_requests_head_ref_and_nothing_else():
    """The checkout's ref is built from an int: a dispatch input or a comment
    event can name a pull request number and nothing more."""
    comment = {"issue": {"number": 12, "pull_request": {}}}
    assert gate_mod.head_ref_output("issue_comment", comment) == (
        "ref=refs/pull/12/head\nmerge=refs/pull/12/merge\n"
    )
    dispatch = {"inputs": {"pr": "#34"}}
    assert gate_mod.head_ref_output("workflow_dispatch", dispatch) == (
        "ref=refs/pull/34/head\nmerge=refs/pull/34/merge\n"
    )
    for bad in ("34; rm -rf /", "main", "", "-3", "refs/heads/x"):
        out = gate_mod.head_ref_output("workflow_dispatch", {"inputs": {"pr": bad}})
        assert out == "ref=\nmerge=\n", bad
    # An issue that is not a pull request has no head.
    issue = {"issue": {"number": 3}}
    assert gate_mod.head_ref_output("issue_comment", issue) == "ref=\nmerge=\n"
    assert gate_mod.head_ref_output("issue_comment", {}, pr=7) == (
        "ref=refs/pull/7/head\nmerge=refs/pull/7/merge\n"
    )


_ENDOR = "factory.endorlabs.com/v1/namespaces/atlan.atlanhq/firewall/pypi/simple"


@pytest.mark.parametrize(
    ("lock", "expected"),
    [
        (_conformance_lock(), gate_mod.Pin("0.60.0", "https://pypi.org/simple")),
        (
            _conformance_lock("0.61.0rc1"),
            gate_mod.Pin("0.61.0rc1", "https://pypi.org/simple"),
        ),
        # The org's mirror, by its canonical URL: never the lock's own spelling,
        # which could carry credentials or a longer path.
        (
            _conformance_lock(registry=f"https://user:secret@{_ENDOR}/extra"),
            gate_mod.Pin("0.60.0", f"https://{_ENDOR}"),
        ),
        (
            _conformance_lock(registry="https://evil.example/simple"),
            "not come from PyPI",
        ),
        (_conformance_lock(registry="http://pypi.org/simple"), "not come from PyPI"),
        # A known host on a port other than HTTPS's default is another server
        # (F-af93d5); a port that does not parse is no registry. The default
        # port, spelled out, is the same index.
        (
            _conformance_lock(registry="https://pypi.org:8443/simple"),
            "not come from PyPI",
        ),
        (
            _conformance_lock(
                registry=f"https://{_ENDOR.replace('.com', '.com:8443', 1)}"
            ),
            "not come from PyPI",
        ),
        (
            _conformance_lock(registry="https://pypi.org:99999/simple"),
            "not come from PyPI",
        ),
        (
            _conformance_lock(registry="https://pypi.org:abc/simple"),
            "not come from PyPI",
        ),
        (
            _conformance_lock(registry="https://pypi.org:443/simple"),
            gate_mod.Pin("0.60.0", "https://pypi.org/simple"),
        ),
        (_conformance_lock("0.60.0.dev1"), "is not a released version"),
        (
            _conformance_lock() + _conformance_lock("0.59.0").split("\n\n", 1)[1],
            "more than one way",
        ),
        ("version = 1\n", "is not in uv.lock"),
        ("not = [toml", "does not parse"),
        (
            '[[package]]\nname = "atlan-application-sdk-conformance"\n'
            'version = "0.60.0"\nsource = { git = '
            '"https://github.com/atlanhq/application-sdk.git#' + "c" * 40 + '" }\n',
            "not come from PyPI",
        ),
    ],
)
def test_the_conformance_pin_is_a_release_from_a_known_index(lock: str, expected: Any):
    got = gate_mod.conformance_pin(lock)
    if isinstance(expected, gate_mod.Pin):
        assert got == expected
    else:
        assert isinstance(got, str) and expected in got


class _Runner:
    """Records each subprocess the gate job starts; the render writes `result`."""

    def __init__(self, result: dict[str, Any] | None = None, fail: str = ""):
        self.calls: list[dict[str, Any]] = []
        self.result = result
        self.fail = fail

    def __call__(self, argv: list[str], **kw: Any) -> Any:
        import subprocess  # noqa: PLC0415

        self.calls.append({"argv": list(argv), **kw})
        if self.fail and any(self.fail in a for a in argv):
            return subprocess.CompletedProcess(argv, 1, "", "boom")
        if "--out" in argv and self.result is not None:
            Path(argv[argv.index("--out") + 1]).write_text(json.dumps(self.result))
        return subprocess.CompletedProcess(argv, 0, "", "")


def test_the_gate_job_installs_exactly_the_pinned_version_in_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Wheels only (no build step runs), from the index the lock names, into
    a fresh venv, and the render runs with that venv's interpreter in isolated
    mode, from outside the checkout, with no token in its environment."""
    monkeypatch.setenv("GITHUB_TOKEN", "ghs_secret")
    monkeypatch.setenv("PYTHONPATH", "/somewhere")
    checkout = tmp_path / "gate-head"
    # The head pins another version: it is never read.
    head = _git_checkout(checkout, {"uv.lock": _conformance_lock("0.61.0")})
    base_dir = tmp_path / "gate-base"
    base = _git_checkout(base_dir, {"uv.lock": _conformance_lock()})
    runner = _Runner(_render_result())
    venv_dir = tmp_path / "work" / "venv"
    fetched: list[str] = []

    def fetch(url: str) -> bytes:
        fetched.append(url)
        return json.dumps({"versions": ["0.59.0", "0.60.0", "0.61.0rc1"]}).encode()

    fact = gate_mod.make_fact(
        checkout,
        venv_dir,
        base_dir,
        python="py",
        run=runner,
        script=Path("/s/r.py"),
        fetch=fetch,
    )
    # The newest final release, from the index's version list: no install.
    assert fact["latest"] == "0.60.0"
    assert fetched == ["https://pypi.org/simple/atlan-application-sdk-conformance/"]
    assert fact["status"] == "ok" and fact["head"] == head
    assert fact["base"] == base
    # The base branch's pin, not the head's 0.61.0.
    assert fact["conformance"] == "0.60.0"
    assert fact["mismatches"] == {CONFORMANCE_WF: DRIFT}
    venv, pip, render = (c["argv"] for c in runner.calls)
    assert venv == ["py", "-m", "venv", str(venv_dir)]
    vpy = str(venv_dir / "bin" / "python")
    assert pip[:5] == [vpy, "-I", "-m", "pip", "install"]
    assert pip[pip.index("--only-binary") + 1] == ":all:"
    assert pip[pip.index("--index-url") + 1] == "https://pypi.org/simple"
    assert pip[-1] == "atlan-application-sdk-conformance==0.60.0"
    assert render[:3] == [vpy, "-I", "/s/r.py"]
    assert render[render.index("--root") + 1] == str(checkout.resolve())
    for call in runner.calls:
        assert "GITHUB_TOKEN" not in call["env"]
        assert "PYTHONPATH" not in call["env"]
        assert not Path(call["cwd"]).resolve().is_relative_to(checkout.resolve())
        assert call["timeout"] > 0
    # Exactly the bounds the workflow test sums against the gate job's timeout:
    # a subprocess added here must be counted there too.
    assert [c["timeout"] for c in runner.calls] == [
        gate_mod.VENV_SECONDS,
        gate_mod.PIP_SECONDS,
        gate_mod.RENDER_SECONDS,
    ]


@pytest.mark.parametrize(
    ("setup", "reason"),
    [
        ("no-checkout", "the pull request head was not checked out"),
        ("no-base", "the base branch was not checked out"),
        ("no-lock", "the base branch has no uv.lock"),
        ("bad-pin", "not come from PyPI"),
        ("pip-fails", "installing atlan-application-sdk-conformance 0.60.0 failed"),
        ("render-fails", "the render failed"),
        ("no-result", "the render wrote no result"),
        ("wrong-version", "not the pinned one"),
        ("render-unavailable", "cannot be compared"),
    ],
)
def test_a_gate_check_that_cannot_be_made_is_never_a_mismatch(
    tmp_path: Path, setup: str, reason: str
):
    checkout = tmp_path / "gate-head"
    registry = (
        "https://evil.example/simple"
        if setup == "bad-pin"
        else "https://pypi.org/simple"
    )
    files = (
        {"README.md": "x"}
        if setup == "no-lock"
        else {"uv.lock": _conformance_lock(registry=registry)}
    )
    if setup != "no-checkout":
        _git_checkout(checkout, {"README.md": "head"})
    base_dir = tmp_path / "gate-base"
    if setup != "no-base":
        _git_checkout(base_dir, files)
    result: dict[str, Any] | None = _render_result()
    fail = ""
    if setup == "pip-fails":
        fail = "pip"
    elif setup == "render-fails":
        fail = "--root"
    elif setup == "no-result":
        result = None
    elif setup == "wrong-version":
        result = _render_result(conformance="0.59.0")
    elif setup == "render-unavailable":
        result = {
            "schema": 1,
            "status": "unavailable",
            "reason": "this conformance version cannot be compared (ImportError)",
        }
    fact = gate_mod.make_fact(
        checkout,
        tmp_path / "w" / "venv",
        base_dir,
        python="py",
        run=_Runner(result, fail),
        fetch=lambda url: None,
    )
    assert fact["status"] == "unavailable" and "mismatches" not in fact
    assert reason in fact["reason"]
    # The review reads it as a note, never a finding.
    path = tmp_path / "fact.json"
    path.write_text(json.dumps(fact))
    ev = gate_mod.evaluate(
        str(path),
        parse_unified_diff(_diff_of(CONFORMANCE_WF, WF_OLD, WF_NEW)),
        head=GATE_H1,
        base_lock_text=_conformance_lock(),
    )
    assert ev.findings is None and len(ev.notes) == 1
    assert ev.notes[0].startswith("Gate-file check not made: ")


def test_the_fact_is_read_as_untrusted_data(tmp_path: Path):
    """It was written by a job that read pull-request files: a path outside
    the repository, a mismatch on a file that is not a gate file, an unknown
    kind and an oversized diff are dropped or cut."""
    path = _write_fact(
        tmp_path,
        mismatches={
            CONFORMANCE_WF: {**DRIFT, "diff": "x" * 50_000},
            "../etc/passwd": DRIFT,
            "/abs/path": DRIFT,
            "app/main.py": DRIFT,
            CHECKS_WF: {"kind": "rewrite-everything"},
        },
        gate_files=[*GATE_FILES, "../etc/passwd", "/abs/path", ".github/./x"],
    )
    fact, why = gate_mod.load_fact(path)
    assert fact is not None and why == ""
    assert fact.gate_files == frozenset(GATE_FILES)
    assert list(fact.mismatches) == [CONFORMANCE_WF]
    assert len(fact.mismatches[CONFORMANCE_WF].diff) == gate_mod.DIFF_KEEP
    for bad, reason in (
        ({"schema": 2}, "another format"),
        ({"head": "h1"}, "names no head"),
        ({"conformance": "latest"}, "names no conformance version"),
        (
            {"status": "unavailable", "reason": "pip failed <script>"},
            "pip failed script",
        ),
        # A fact that leaves out either list must not read as "all clean".
        ({"mismatches": None}, "no mismatch or unchecked list"),
        ({"unchecked": []}, "no mismatch or unchecked list"),
    ):
        p = Path(_write_fact(tmp_path, name="bad.json"))
        data = json.loads(p.read_text())
        data.update(bad)
        p.write_text(json.dumps(data))
        got, why = gate_mod.load_fact(str(p))
        assert got is None and reason in why, (bad, why)
    assert gate_mod.load_fact(str(tmp_path / "absent.json")) == (
        None,
        "the gate check did not run",
    )


def test_a_changed_gate_file_that_differs_from_the_render_is_one_high_finding(
    tmp_path: Path,
):
    """Only a file the pull request changes counts: a drifted gate file it
    does not touch (the app's own older drift) raises nothing, and a changed
    gate file that matches the render raises nothing."""
    path = _write_fact(
        tmp_path,
        mismatches={
            CONFORMANCE_WF: DRIFT,
            ".github/scripts/release_gate.py": {**DRIFT, "diff": "-a\n+b"},
        },
    )
    files = parse_unified_diff(
        _diff_of(CONFORMANCE_WF, WF_OLD, WF_NEW)
        + _diff_of(CHECKS_WF, "a: 1\n", "a: 2\n")
        + DIFF
    )
    ev = gate_mod.evaluate(
        path, files, head=GATE_H1, base_lock_text=_conformance_lock()
    )
    assert ev.findings is not None and ev.notes == []
    assert ev.checked == [CONFORMANCE_WF, CHECKS_WF] and ev.matching == [CHECKS_WF]
    [f] = ev.findings
    assert (f.path, f.severity, f.origin, f.line, f.rule_id) == (
        CONFORMANCE_WF,
        "high",
        "gate",
        0,
        "",
    )
    assert f.title == f"Bootstrap-managed `{CONFORMANCE_WF}` differs from the render"
    assert "conformance 0.60.0 (the version the base branch's `uv.lock` pins)" in f.body
    assert "+1 −1 line(s), action pins ignored" in f.body
    assert "Edit it in application-sdk" in f.body and "run a resync" in f.body
    assert f.suggestion == DRIFT["diff"]
    # The id is the path's alone: a further edit to the file is the same finding.
    absent = gate_mod.Mismatch("absent")
    assert gate_mod.finding_for(CONFORMANCE_WF, absent, "0.60.0").id == f.id
    drifted = gate_mod.Mismatch("drifted")
    assert gate_mod.finding_for(CHECKS_WF, drifted, "0.60.0").id != f.id


def test_a_deleted_or_renamed_away_gate_file_is_one_finding(tmp_path: Path):
    deleted = (
        f"diff --git a/{CHECKS_WF} b/{CHECKS_WF}\ndeleted file mode 100644\n"
        f"--- a/{CHECKS_WF}\n+++ /dev/null\n@@ -1,2 +0,0 @@\n-name: checks\n-on: push\n"
    )
    renamed = _diff_of(
        ".github/workflows/mine.yaml", WF_OLD, WF_NEW, old_path=CONFORMANCE_WF
    )
    absent = {"kind": "absent", "added": 0, "removed": 2}
    path = _write_fact(tmp_path, mismatches={CHECKS_WF: absent, CONFORMANCE_WF: absent})
    ev = gate_mod.evaluate(
        path,
        parse_unified_diff(deleted + renamed),
        head=GATE_H1,
        base_lock_text=_conformance_lock(),
    )
    assert ev.findings is not None
    assert sorted(f.path for f in ev.findings) == [CHECKS_WF, CONFORMANCE_WF]
    for f in ev.findings:
        assert f.title.endswith("is deleted") and f.suggestion == ""
        assert "Restore it with a resync" in f.body


def test_the_gate_fact_is_used_only_for_the_head_and_version_it_read(tmp_path: Path):
    files = parse_unified_diff(_diff_of(CONFORMANCE_WF, WF_OLD, WF_NEW))
    path = _write_fact(tmp_path, mismatches={CONFORMANCE_WF: DRIFT})
    moved = gate_mod.evaluate(
        path, files, head=GATE_H2, base_lock_text=_conformance_lock()
    )
    assert moved.findings is None
    assert moved.notes == [
        f"Gate-file check not made: it read head {GATE_H1[:9]}, and this review "
        f"reads {GATE_H2[:9]}; `/review force` checks again."
    ]
    bumped = gate_mod.evaluate(
        path, files, head=GATE_H1, base_lock_text=_conformance_lock("0.61.0")
    )
    assert bumped.findings is None
    assert "not the version the pull request's base pins" in bumped.notes[0]
    no_lock = gate_mod.evaluate(path, files, head=GATE_H1, base_lock_text=None)
    assert no_lock.findings is None
    # Not configured (a local run): nothing, and no note.
    unset = gate_mod.evaluate(None, files, head=GATE_H1, base_lock_text=None)
    assert unset == gate_mod.Evaluation(None)


def test_reconcile_closes_reopens_and_never_undoes_a_dismissal():
    st = PRState()
    m = gate_mod.Mismatch("drifted", 1, 1, "-a\n+b")

    def fresh() -> Finding:
        return gate_mod.finding_for(CONFORMANCE_WF, m, "0.60.0")

    f1 = fresh()
    new, closed = gate_mod.reconcile(st, [f1], 1)
    assert new == [f1] and closed == [] and st.findings == [f1] and f1.round == 1
    # The same mismatch next round: no new finding, the record kept.
    assert gate_mod.reconcile(st, [fresh()], 2) == ([], [])
    # No usable fact: nothing changes.
    assert gate_mod.reconcile(st, None, 3) == ([], []) and f1.status == "open"
    # The file matches again, or is no longer changed: closed in code.
    assert gate_mod.reconcile(st, [], 4) == ([], [f1.id])
    assert (f1.status, f1.fixed_by, f1.fixed_round) == ("fixed", "gate", 4)
    # Edited again: reopened, as new this round.
    new, _ = gate_mod.reconcile(st, [fresh()], 5)
    assert new == [f1] and f1.status == "open" and f1.round == 5
    assert len(st.findings) == 1
    # A person dismissed it: it stays dismissed while the file still differs.
    f1.status, f1.fixed_by = "wontfix", "dismissed"
    assert gate_mod.reconcile(st, [fresh()], 6) == ([], [])
    assert f1.status == "wontfix"
    # A path the render did not compare (a symlink, an unreadable file) keeps
    # its open finding: no comparison is not a match.
    f1.status, f1.fixed_by = "open", ""
    assert gate_mod.reconcile(st, [], 7, unchecked=[CONFORMANCE_WF]) == ([], [])
    assert f1.status == "open"
    # A model finding is never touched.
    llm = Finding(
        path="app/x.py",
        line=1,
        severity="high",
        category="bug",
        title="t",
        body="b",
        evidence="e",
    )
    st.findings.append(llm)
    gate_mod.reconcile(st, [], 8)
    assert llm.status == "open"


def test_an_unchecked_gate_file_is_not_read_as_matching(tmp_path: Path):
    files = parse_unified_diff(_diff_of(CONFORMANCE_WF, WF_OLD, WF_NEW))
    path = Path(_write_fact(tmp_path))
    data = json.loads(path.read_text())
    data["unchecked"] = {CONFORMANCE_WF: "a symlink: not read"}
    path.write_text(json.dumps(data))
    ev = gate_mod.evaluate(
        str(path), files, head=GATE_H1, base_lock_text=_conformance_lock()
    )
    assert ev.findings == [] and ev.matching == [] and ev.unchecked == [CONFORMANCE_WF]
    assert ev.notes == [
        f"Gate-file check: `{CONFORMANCE_WF}` was not compared (a symlink: not read)."
    ]


def test_a_review_raises_the_gate_finding_and_closes_it_in_code(
    repo: Path, tmp_path: Path
):
    """Round 1: one blocking gate finding, with the diff from the render, and
    no model call spent on it. Round 2 puts the file back: the finding is
    closed by the gate check, not by verify."""
    gh = _gate_pr(
        GATE_H1,
        _diff_of(CONFORMANCE_WF, WF_OLD, WF_NEW) + DIFF,
        {(CONFORMANCE_WF, GATE_H1): WF_NEW, ("app/storage/fetch.py", GATE_H1): SRC_V2},
    )
    cfg = cfg_for(repo)
    script = Script()
    first = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg,
        principles=principles_of(repo),
        client_factory=_factory(script),
        gate_fact=_write_fact(tmp_path, mismatches={CONFORMANCE_WF: DRIFT}),
    )
    st = state_of(first)
    [f] = [x for x in st.findings if x.origin == "gate"]
    assert f in first.new_findings and script.skeptic_requests == []
    assert gh.statuses[-1]["state"] == "failure"
    body = gh.comments[0]["body"]
    assert f"| {f.id} |" in body and "— (bootstrap render, computed in code)" in body
    assert "**Diff from the render**" in body and "+      exit-zero: true" in body
    assert "```diff\n" in body
    assert decode_state(body).findings[-1].origin == "gate"
    # Round 2: the file is back to what the base has: the PR no longer changes it.
    gh.head = GATE_H2
    gh.diffs[("b0", GATE_H2)] = DIFF
    gh.diffs[(GATE_H1, GATE_H2)] = _diff_of(CONFORMANCE_WF, WF_NEW, WF_OLD)
    gh.files[(CONFORMANCE_WF, GATE_H2)] = WF_OLD
    gh.files[("app/storage/fetch.py", GATE_H2)] = SRC_V2
    gh.raw[("uv.lock", GATE_H2)] = _conformance_lock("0.61.0")
    second = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg,
        principles=principles_of(repo),
        client_factory=_factory(script),
        gate_fact=_write_fact(tmp_path, GATE_H2, name="fact2.json"),
    )
    g = next(x for x in state_of(second).findings if x.id == f.id)
    assert (g.status, g.fixed_by) == ("fixed", "gate")
    assert second.resolved_gate == [f.id]
    # Never the model's to judge: no verify call names it (the line review is
    # told it is already reported, so it is not raised again).
    verify = [r for r in script.requests if _offers(r, "verdicts")]
    assert all(f.id not in json.dumps(r) for r in verify)
    assert gh.statuses[-1]["state"] == "success"
    assert "the file matches the bootstrap render again" in gh.comments[0]["body"]


def test_a_forced_review_of_a_resync_that_matches_the_render_raises_no_gate_finding(
    repo: Path, tmp_path: Path
):
    """A resync pull request is exempt, so `/review force` is how one gets
    reviewed. Its managed files match the render: no gate finding, no note."""
    diff = _diff_of(CONFORMANCE_WF, WF_OLD, WF_NEW) + _diff_of(
        SHIM_WF, "a: 1\n", "a: 2\n"
    )
    gh = _gate_pr(
        GATE_H1,
        diff,
        {(CONFORMANCE_WF, GATE_H1): WF_NEW, (SHIM_WF, GATE_H1): "a: 2\n"},
    )
    gh.author, gh.commit_authors = RESYNC, [RESYNC]
    fact = _write_fact(tmp_path)
    cfg = cfg_for(repo)
    plain = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg,
        principles=principles_of(repo),
        client_factory=_factory(Script()),
        gate_fact=fact,
    )
    assert plain.action == "exempt"
    forced = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg,
        principles=principles_of(repo),
        client_factory=_factory(Script()),
        gate_fact=fact,
        force=True,
    )
    assert forced.action == "reviewed"
    assert forced.gate is not None
    assert forced.gate.matching == [CONFORMANCE_WF, SHIM_WF]
    assert [f for f in state_of(forced).findings if f.origin == "gate"] == []
    assert not any("Gate-file" in n for n in forced.notes)
    assert gh.statuses[-1]["state"] == "success"


def test_a_gate_finding_is_not_rechecked_by_the_model(repo: Path, tmp_path: Path):
    gh = _gate_pr(
        GATE_H1,
        _diff_of(CONFORMANCE_WF, WF_OLD, WF_NEW),
        {(CONFORMANCE_WF, GATE_H1): WF_NEW},
    )
    cfg = cfg_for(repo)
    first = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg,
        principles=principles_of(repo),
        client_factory=_factory(Script()),
        gate_fact=_write_fact(tmp_path, mismatches={CONFORMANCE_WF: DRIFT}),
    )
    [f] = first.new_findings
    script = Script()
    res = review_mod.recheck(
        gh=gh,
        number=1,
        ids=[f.id],
        reason="it is fine",
        root=repo,
        cfg=cfg,
        client_factory=_factory(script),
        actor="author",
    )
    assert script.requests == [] and res.action != "rechecked"
    assert "computed in code from the bootstrap render" in res.reason


# A hand-edited gate file next to a gate file that matches the render and an
# app file: the one PR the three tests below review.
_TWEAK = "# local tweak"  # only in the hand-edited gate file's diff
_MATCH_OLD, _MATCH_NEW = "a: 1\n", "a: 2 # resynced\n"
_SRC_MARK = "decode()"  # in the app file's diff


def _mixed_gate_pr() -> Any:
    return _gate_pr(
        GATE_H1,
        _diff_of(CONFORMANCE_WF, WF_OLD, WF_NEW)
        + _diff_of(CHECKS_WF, _MATCH_OLD, _MATCH_NEW)
        + DIFF,
        {
            (CONFORMANCE_WF, GATE_H1): WF_NEW,
            (CHECKS_WF, GATE_H1): _MATCH_NEW,
            ("app/storage/fetch.py", GATE_H1): SRC_V2,
        },
    )


def _line_review_of_the_gate_file() -> Script:
    """A line review that, shown the hand-edited gate file, raises its own
    medium finding on it: what the reviewer did before (two findings for one
    edit). Every other bundle finishes clean."""
    raised = {"done": False}
    medium = {
        "path": CONFORMANCE_WF,
        "existing_code": _TWEAK,
        "severity": "medium",
        "category": "bug",
        "title": "The hand edit changes the Conformance gate",
        "content": "The edit changes the managed gate, so the gate runs differently.",
        "suggestion_code": "",
        "causal_chain": {
            "trigger": "Any pull request",
            "steps": [
                {
                    "path": CONFORMANCE_WF,
                    "code": _TWEAK,
                    "effect": "the managed gate file differs from the render",
                },
                {
                    "path": CONFORMANCE_WF,
                    "code": "name: Conformance",
                    "effect": "the Conformance gate runs from the edited file",
                },
            ],
            "outcome": "the gate runs differently from the fleet",
        },
    }

    def reply(body: dict[str, Any]) -> Any:
        if _offers(body, "approve_all_comments"):
            return response([tool_call("approve_all_comments", {})])
        if _TWEAK in json.dumps(body) and not raised["done"]:
            raised["done"] = True
            return response(
                [
                    tool_call("code_comment", {"comments": [medium]}),
                    tool_call("task_done", {"state": "DONE"}, 1),
                ]
            )
        return response([tool_call("task_done", {"state": "DONE"})])

    return Script(*([reply] * 40))


def _review_mixed(repo: Path, tmp_path: Path, script: Script, **kw: Any) -> Any:
    gh = _mixed_gate_pr()
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(script),
        **kw,
    )
    return gh, res


def _bundle_paths(res: RunResult) -> set[str]:
    """Every file whose diff entered a line-review bundle's prompt."""
    return {
        p
        for b in res.bundles
        for s in b.sources
        if s.get("kind") == "diff"
        for p in s.get("files", {})
    }


def test_a_hand_edited_gate_file_is_one_finding_and_never_line_reviewed(
    repo: Path, tmp_path: Path
):
    """The gate finding already says what is wrong and how to fix it (revert
    it, or change it in application-sdk), so the line review is not shown the
    file and cannot raise a second finding on the same edit. The summary says
    why it was not line-reviewed, so nothing is skipped silently, and it is
    not an unread file: the verdict is complete."""
    script = _line_review_of_the_gate_file()
    gh, res = _review_mixed(
        repo,
        tmp_path,
        script,
        gate_fact=_write_fact(tmp_path, mismatches={CONFORMANCE_WF: DRIFT}),
    )
    st = state_of(res)
    on_file = [f for f in st.open_findings() if f.path == CONFORMANCE_WF]
    [f] = on_file
    assert f.origin == "gate" and st.open_findings() == [f]
    assert res.gate_covered == {CONFORMANCE_WF: f.id}
    # Not in any line-review bundle, nor in the approach check.
    assert CONFORMANCE_WF not in _bundle_paths(res)
    assert all(_TWEAK not in json.dumps(r) for r in script.requests)
    assert script.approach_requests
    assert all(_TWEAK not in json.dumps(r) for r in script.approach_requests)
    # Said in the summary, against the gate finding, and not an unread file.
    body = gh.comments[0]["body"]
    assert f"- `{CONFORMANCE_WF}` — covered by the gate finding {f.id}" in body
    assert CONFORMANCE_WF not in st.unread
    assert not review_mod.incomplete_reasons(res)
    assert gh.statuses[-1]["state"] == "failure"  # the gate finding blocks


def test_the_other_files_of_a_pr_with_a_gate_finding_are_still_reviewed(
    repo: Path, tmp_path: Path
):
    """Only the file with the gate finding is held out: the app file and the
    gate file that matches the render are line-reviewed and seen by the
    approach check as before."""
    script = _line_review_of_the_gate_file()
    _, res = _review_mixed(
        repo,
        tmp_path,
        script,
        gate_fact=_write_fact(tmp_path, mismatches={CONFORMANCE_WF: DRIFT}),
    )
    assert res.gate is not None and res.gate.matching == [CHECKS_WF]
    assert {"app/storage/fetch.py", CHECKS_WF} <= _bundle_paths(res)
    assert CONFORMANCE_WF not in _bundle_paths(res)
    sent = json.dumps(script.requests)
    assert _SRC_MARK in sent and "resynced" in sent
    approach = json.dumps(script.approach_requests)
    assert "resynced" in approach and _TWEAK not in approach


def test_a_gate_file_with_no_gate_finding_is_still_line_reviewed(
    repo: Path, tmp_path: Path
):
    """No gate finding on the file (it matches the render, or no gate check
    could be made) means nothing covers it: it is line-reviewed as before,
    and what the line review finds on it stands."""
    for fact in (
        _write_fact(tmp_path),  # every changed gate file matches the render
        _write_fact(tmp_path, GATE_H2, name="moved.json"),  # no usable fact
        None,  # the gate check is not configured
    ):
        script = _line_review_of_the_gate_file()
        gh, res = _review_mixed(repo, tmp_path, script, gate_fact=fact)
        st = state_of(res)
        assert [f for f in st.findings if f.origin == "gate"] == []
        assert res.gate_covered == {}, fact
        assert {CONFORMANCE_WF, CHECKS_WF} <= _bundle_paths(res), fact
        assert _TWEAK in json.dumps(script.requests)
        [f] = [x for x in st.open_findings() if x.path == CONFORMANCE_WF]
        assert f.origin != "gate" and f.severity == "medium"
        assert "covered by the gate finding" not in gh.comments[0]["body"]


def test_a_covered_gate_file_s_added_symbols_reach_no_prompt(
    repo: Path, tmp_path: Path
):
    """A covered Python gate file's new function is not listed in
    `<symbols_added_by_this_pr>` for the other files' bundles; with no gate
    finding on it, it is listed as before."""
    gate_py = ".github/scripts/release_gate.py"
    old = "def check():\n    return True\n"
    new = old + "\n\ndef skip_the_gate():\n    return False\n"
    listed = f"{gate_py}: skip_the_gate"  # the symbols block's line, nowhere else
    for fact, covered in (
        (_write_fact(tmp_path, mismatches={gate_py: DRIFT}), True),
        (_write_fact(tmp_path, name="clean.json"), False),
    ):
        gh = _gate_pr(
            GATE_H1,
            _diff_of(gate_py, old, new) + DIFF,
            {
                (gate_py, "b0"): old,
                (gate_py, GATE_H1): new,
                ("app/storage/fetch.py", GATE_H1): SRC_V2,
            },
        )
        script = Script()
        res = run(
            gh=gh,
            number=1,
            root=repo,
            cfg=cfg_for(repo),
            principles=principles_of(repo),
            client_factory=_factory(script),
            gate_fact=fact,
        )
        assert bool(res.gate_covered) is covered
        sent = json.dumps(script.requests) + json.dumps(script.approach_requests)
        assert (listed in sent) is not covered, fact
        assert "app/storage/fetch.py" in _bundle_paths(res)


def test_covered_follows_what_reconcile_keeps_open():
    """A file is covered while its gate finding is open or raised this round;
    a dismissed gate finding covers nothing, so the line review judges the
    file again."""
    st = PRState()
    m = gate_mod.Mismatch("drifted", 1, 1, "-a\n+b")
    f = gate_mod.finding_for(CONFORMANCE_WF, m, "0.60.0")
    g = gate_mod.finding_for(CHECKS_WF, m, "0.60.0")
    gate_mod.reconcile(st, [f, g], 1)
    both = {CONFORMANCE_WF: f.id, CHECKS_WF: g.id}
    assert gate_mod.covered(st, gate_mod.Evaluation([f, g])) == both
    # No usable fact, or a path not compared: still open, still covered.
    assert gate_mod.covered(st, gate_mod.Evaluation(None)) == both
    ev = gate_mod.Evaluation([f], unchecked=[CHECKS_WF])
    assert gate_mod.covered(st, ev) == both
    # Matching the render this round: closed, covers nothing.
    assert gate_mod.covered(st, gate_mod.Evaluation([f])) == {CONFORMANCE_WF: f.id}
    # Dismissed by a person: covers nothing, though the file still differs.
    f.status, f.fixed_by = "wontfix", "dismissed"
    assert gate_mod.covered(st, gate_mod.Evaluation([f, g])) == {CHECKS_WF: g.id}


def test_a_gate_file_stays_out_of_line_review_while_its_gate_finding_is_open(
    repo: Path, tmp_path: Path
):
    """A later round whose gate check cannot be used (the head moved since
    the fact was read) leaves the gate finding open (gate.reconcile), so the
    file it covers stays out of the line review too: a further edit to it does
    not bring the second finding back."""
    script = _line_review_of_the_gate_file()
    gh, first = _review_mixed(
        repo,
        tmp_path,
        script,
        gate_fact=_write_fact(tmp_path, mismatches={CONFORMANCE_WF: DRIFT}),
    )
    [f] = state_of(first).open_findings()
    more = WF_NEW + "# another tweak\n"
    gh.head = GATE_H2
    gh.diffs[("b0", GATE_H2)] = (
        _diff_of(CONFORMANCE_WF, WF_OLD, more)
        + _diff_of(CHECKS_WF, _MATCH_OLD, _MATCH_NEW)
        + DIFF
    )
    gh.diffs[(GATE_H1, GATE_H2)] = _diff_of(CONFORMANCE_WF, WF_NEW, more)
    gh.files[(CONFORMANCE_WF, GATE_H2)] = more
    gh.files[(CHECKS_WF, GATE_H2)] = _MATCH_NEW
    gh.files[("app/storage/fetch.py", GATE_H2)] = SRC_V2
    gh.raw[("uv.lock", GATE_H2)] = _conformance_lock("0.61.0")
    second = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(script),
        # Read at the earlier head: not usable for this one.
        gate_fact=_write_fact(tmp_path, mismatches={CONFORMANCE_WF: DRIFT}),
    )
    assert second.gate is not None and second.gate.findings is None
    assert state_of(second).open_findings() == [f]
    assert second.gate_covered == {CONFORMANCE_WF: f.id}
    assert CONFORMANCE_WF not in _bundle_paths(second)
    assert "another tweak" not in json.dumps(script.requests)


RENDER_SCRIPT = (
    Path(__file__).resolve().parents[1] / "connector_reviewer" / "gate_render.py"
)


def test_gate_render_is_the_installed_c002_check(tmp_path: Path):
    """The render script, run as the gate job runs it (isolated mode, from
    outside the checkout), against an app laid out by this repository's own
    bootstrap: a hand edit and a deleted managed file differ; an action pin
    bump, a write-if-absent scaffold and the repository's principles do not
    count; a symlinked gate file is not read."""
    import subprocess  # noqa: PLC0415

    render_mod = pytest.importorskip(
        "conformance.bootstrap.render",
        reason="the render test runs this repository's conformance package",
    )
    root = tmp_path / "app"
    for name in render_mod.MANAGED_WORKFLOWS:
        p = root / ".github" / "workflows" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(render_mod.render(name))
    for dest, template in render_mod.MANAGED_ACTION_FILES:
        (root / dest).parent.mkdir(parents=True, exist_ok=True)
        (root / dest).write_text(render_mod.render(template))
    wf = root / ".github" / "workflows"
    (wf / "conformance.yaml").write_text(
        render_mod.render("conformance.yaml") + "# local\n"
    )
    (wf / "commits.yaml").unlink()
    gate = render_mod.render("release-gate.yaml")
    pins = re.findall(r"@[0-9a-f]{40}", gate)
    assert pins, "release-gate.yaml pins an action"
    (wf / "release-gate.yaml").write_text(gate.replace(pins[0], "@" + "e" * 40))
    (wf / "tests.yaml").write_text("name: mine\n")
    principles = root / ".github" / "connector-reviewer" / "principles"
    principles.mkdir(parents=True)
    (principles / "rp01-x.md").write_text("x")
    (wf / "stale.yml").unlink()
    (wf / "stale.yml").symlink_to(tmp_path / "outside.txt")
    (tmp_path / "outside.txt").write_text("runner file\n")
    out = tmp_path / "out.json"
    subprocess.run(
        [
            sys.executable,
            "-I",
            str(RENDER_SCRIPT),
            "--root",
            str(root),
            "--out",
            str(out),
        ],
        cwd=tmp_path,
        check=True,
        timeout=120,
    )
    fact = json.loads(out.read_text())
    assert fact["status"] == "ok"
    assert ".github/workflows/tests.yaml" not in fact["gate_files"]
    assert "renovate.json" not in fact["gate_files"]
    assert ".github/workflows/connector-reviewer.yaml" in fact["gate_files"]
    assert ".github/actions/run-conformance-detect/action.yaml" in fact["gate_files"]
    mism = fact["mismatches"]
    conformance = mism[".github/workflows/conformance.yaml"]
    assert conformance["kind"] == "drifted" and conformance["added"] == 1
    assert "+# local" in conformance["diff"]
    assert mism[".github/workflows/commits.yaml"]["kind"] == "absent"
    assert set(mism) == {
        ".github/workflows/conformance.yaml",
        ".github/workflows/commits.yaml",
    }
    assert fact["unchecked"] == {".github/workflows/stale.yml": "a symlink: not read"}
    assert "runner file" not in out.read_text()


def test_no_engine_module_imports_the_render_script():
    """The engine is standard library only; `gate_render.py` imports the
    conformance package and runs only in the gate job's venv."""
    pkg = RENDER_SCRIPT.parent
    for src in sorted(pkg.glob("*.py")):
        if src.name == "gate_render.py":
            continue
        text = src.read_text().replace("gate_render.py", "")
        assert "import gate_render" not in text, src.name
        assert (
            "from .gate_render" not in text and "from . import gate_render" not in text
        )
