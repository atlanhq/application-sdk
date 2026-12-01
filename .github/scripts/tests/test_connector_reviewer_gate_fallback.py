"""connector-reviewer: the fallback for a gate file the pinned SDK version does not manage (FND-5325)."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest
from _connector_reviewer_fixtures import *  # noqa: F403 - pytest collects the shared fixtures from here
from _connector_reviewer_support import (
    _SHA_BASE,
    CHECKS_WF,
    CONFORMANCE_WF,
    DIFF,
    DRIFT,
    GATE_FILES,
    GATE_H1,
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
    _lock,
    _render_result,
    _write_fact,
    cfg_for,
    fake_github,
    principles_of,
    state_of,
)
from connector_reviewer import gate as gate_mod
from connector_reviewer.diff import (
    parse_unified_diff,
)
from connector_reviewer.review import (
    run,
)

# ---- the fallback for a gate file the pinned version does not manage (FND-5325) ----

SHIM_OLD = "name: Connector Reviewer\non: issue_comment\n"
SHIM_NEW = "name: Connector Reviewer\non: [issue_comment, push]\n"
UNMANAGED_FILES = [CONFORMANCE_WF, CHECKS_WF]  # a pinned version without the shim


def _readers(base: dict[str, str | None], head: dict[str, str | None]) -> Any:
    reads: list[tuple[str, str]] = []

    def read_base(p: str) -> str | None:
        reads.append(("base", p))
        return base.get(p)

    def read_head(p: str) -> str | None:
        reads.append(("head", p))
        return head.get(p)

    return read_base, read_head, reads


def _shim_eval(tmp_path: Path, diff: str, base: Any, head: Any, **fact: Any) -> Any:
    read_base, read_head, reads = _readers(base, head)
    ev = gate_mod.evaluate(
        _write_fact(tmp_path, **fact),
        parse_unified_diff(diff),
        head=GATE_H1,
        base_lock_text=_conformance_lock(),
        read_base=read_base,
        read_head=read_head,
    )
    return ev, reads


def test_a_shim_the_pin_does_not_manage_is_compared_with_its_base(tmp_path: Path):
    ev, _ = _shim_eval(
        tmp_path,
        _diff_of(SHIM_WF, SHIM_OLD, SHIM_NEW),
        {SHIM_WF: SHIM_OLD},
        {SHIM_WF: SHIM_NEW},
        gate_files=UNMANAGED_FILES,
    )
    assert ev.notes == []
    [f] = ev.findings
    assert (f.path, f.severity, f.origin) == (SHIM_WF, "high", "gate")
    assert f.title == f"`{SHIM_WF}` is managed by application-sdk and changed here"
    assert "managed by application-sdk: change it there" in f.body
    assert "run a resync" in f.body and "does not manage it yet" in f.body
    assert "+on: [issue_comment, push]" in f.suggestion
    # The same id the render path gives the file, so a later pin that manages
    # it continues the same finding.
    render_id = gate_mod.finding_for(SHIM_WF, gate_mod.Mismatch("drifted"), "x").id
    assert f.id == render_id


def test_an_unchanged_shim_raises_nothing(tmp_path: Path):
    # Not in the diff at all: never read.
    ev, reads = _shim_eval(
        tmp_path,
        DIFF,
        {SHIM_WF: SHIM_OLD},
        {SHIM_WF: SHIM_OLD},
        gate_files=UNMANAGED_FILES,
    )
    assert ev.findings == [] and ev.notes == [] and reads == []
    # In the diff, but its content is the base copy's (line endings aside).
    mode_only = (
        f"diff --git a/{SHIM_WF} b/{SHIM_WF}\nold mode 100644\nnew mode 100755\n"
    )
    ev, _ = _shim_eval(
        tmp_path,
        mode_only,
        {SHIM_WF: SHIM_OLD},
        {SHIM_WF: SHIM_OLD.replace("\n", "\r\n")},
        gate_files=UNMANAGED_FILES,
    )
    assert ev.findings == [] and ev.notes == [] and ev.matching == [SHIM_WF]


def test_a_deleted_shim_the_pin_does_not_manage_is_one_finding(tmp_path: Path):
    deleted = (
        f"diff --git a/{SHIM_WF} b/{SHIM_WF}\ndeleted file mode 100644\n"
        f"--- a/{SHIM_WF}\n+++ /dev/null\n@@ -1,2 +0,0 @@\n"
        "-name: Connector Reviewer\n-on: issue_comment\n"
    )
    ev, _ = _shim_eval(
        tmp_path, deleted, {SHIM_WF: SHIM_OLD}, {}, gate_files=UNMANAGED_FILES
    )
    [f] = ev.findings
    assert f.path == SHIM_WF and "this pull request deletes it" in f.body
    assert f.suggestion == ""


def test_a_shim_the_pin_manages_is_judged_by_the_render_alone(tmp_path: Path):
    """No second finding, and the base is never read for it."""
    ev, reads = _shim_eval(
        tmp_path,
        _diff_of(SHIM_WF, SHIM_OLD, SHIM_NEW),
        {SHIM_WF: SHIM_OLD},
        {SHIM_WF: SHIM_NEW},
        mismatches={SHIM_WF: DRIFT},
    )
    [f] = ev.findings
    assert f.title.endswith("differs from the render") and reads == []
    # And a managed shim that matches the render raises nothing.
    ev, reads = _shim_eval(
        tmp_path,
        _diff_of(SHIM_WF, SHIM_OLD, SHIM_NEW),
        {SHIM_WF: SHIM_OLD},
        {SHIM_WF: SHIM_NEW},
    )
    assert ev.findings == [] and ev.matching == [SHIM_WF] and reads == []


def test_a_shim_whose_base_copy_cannot_be_read_is_a_note_not_a_finding(
    tmp_path: Path,
):
    ev, _ = _shim_eval(
        tmp_path,
        _diff_of(SHIM_WF, SHIM_OLD, SHIM_NEW),
        {SHIM_WF: None},
        {SHIM_WF: SHIM_NEW},
        gate_files=UNMANAGED_FILES,
    )
    assert ev.findings == [] and ev.unchecked == [SHIM_WF]
    assert ev.notes == [
        f"Gate-file check: `{SHIM_WF}` was not compared: its base copy could not "
        "be read."
    ]


def test_a_review_compares_an_unmanaged_shim_with_the_base(repo: Path, tmp_path: Path):
    """Through `run`: the base and head copies come from the GitHub reads."""
    gh = _gate_pr(
        GATE_H1,
        _diff_of(SHIM_WF, SHIM_OLD, SHIM_NEW),
        {(SHIM_WF, GATE_H1): SHIM_NEW},
    )
    gh.files[(SHIM_WF, "b0")] = SHIM_OLD
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(Script()),
        gate_fact=_write_fact(tmp_path, gate_files=UNMANAGED_FILES),
    )
    [f] = [x for x in state_of(res).findings if x.origin == "gate"]
    assert f.path == SHIM_WF and gh.statuses[-1]["state"] == "failure"


def test_a_file_the_pull_request_adds_is_never_a_gate_finding(tmp_path: Path):
    """Only a hand edit or deletion of a file on the base counts. A shim the
    pull request adds is not flagged (not even read), and neither is a new
    file that takes a name the pinned version manages: the render path skips
    it too, since nothing bootstrap installed was edited."""
    ev, reads = _shim_eval(
        tmp_path,
        _diff_of(SHIM_WF, None, SHIM_NEW),
        {},
        {SHIM_WF: SHIM_NEW},
        gate_files=UNMANAGED_FILES,
    )
    assert ev.findings == [] and ev.notes == [] and reads == []
    assert ev.added == [SHIM_WF]
    ev, _ = _shim_eval(
        tmp_path,
        _diff_of(CHECKS_WF, None, "name: mine\n")
        + _diff_of(CONFORMANCE_WF, WF_OLD, WF_NEW, old_path=".github/workflows/x.yaml"),
        {},
        {},
        mismatches={CHECKS_WF: DRIFT, CONFORMANCE_WF: DRIFT},
    )
    assert ev.findings == [] and ev.checked == []
    assert sorted(ev.added) == [CHECKS_WF, CONFORMANCE_WF]


def test_an_edited_existing_shim_is_flagged_and_an_own_workflow_never_is(
    tmp_path: Path,
):
    """Only bootstrap's files are gate files: the pinned version's list and
    the fixed shim allowlist. An app's own workflow, edited or deleted, is
    never compared, though it sits under `.github/`."""
    own = ".github/workflows/nightly.yaml"
    deleted_own = (
        f"diff --git a/{own}2 b/{own}2\ndeleted file mode 100644\n"
        f"--- a/{own}2\n+++ /dev/null\n@@ -1 +0,0 @@\n-name: n\n"
    )
    ev, reads = _shim_eval(
        tmp_path,
        _diff_of(SHIM_WF, SHIM_OLD, SHIM_NEW)
        + _diff_of(own, "name: n\n", "name: m\n")
        + deleted_own,
        {SHIM_WF: SHIM_OLD, own: "name: n\n"},
        {SHIM_WF: SHIM_NEW, own: "name: m\n"},
        gate_files=UNMANAGED_FILES,
    )
    assert [f.path for f in ev.findings] == [SHIM_WF]
    assert {p for _, p in reads} == {SHIM_WF}
    assert gate_mod.UNMANAGED_FALLBACK == (SHIM_WF,)


@pytest.mark.parametrize(
    ("latest", "note"),
    [
        ("0.61.0", True),
        ("0.60.0", False),
        ("", False),  # the lookup failed
        ("0.59.0", False),
        ("0.61.0rc1", False),  # not a final release: never suggested
    ],
)
def test_a_pin_behind_the_latest_release_is_a_note_never_a_finding(
    tmp_path: Path, latest: str, note: bool
):
    path = Path(_write_fact(tmp_path, mismatches={CONFORMANCE_WF: DRIFT}))
    data = json.loads(path.read_text())
    if latest:
        data["latest"] = latest
    path.write_text(json.dumps(data))
    ev = gate_mod.evaluate(
        str(path),
        parse_unified_diff(_diff_of(CONFORMANCE_WF, WF_OLD, WF_NEW)),
        head=GATE_H1,
        base_lock_text=_conformance_lock(),
    )
    bump = [n for n in ev.notes if "is behind" in n]
    assert bump == (
        [
            "Pinned conformance 0.60.0 is behind 0.61.0; bump it with a resync to "
            "pick up newer managed files."
        ]
        if note
        else []
    )
    assert ev.findings is not None and len(ev.findings) == 1  # unchanged by it


def test_the_latest_release_lookup_never_raises():
    def failing(url: str) -> bytes | None:
        return None

    assert gate_mod.latest_release("https://pypi.org/simple", failing) == ""
    for raw in (b"not json", b"[]", b'{"versions": "x"}', b'{"versions": []}'):
        assert (
            gate_mod.latest_release("https://pypi.org/simple", lambda u, r=raw: r) == ""
        )


def test_a_bump_note_never_changes_the_status(repo: Path, tmp_path: Path):
    gh = _gate_pr(GATE_H1, DIFF, {("app/storage/fetch.py", GATE_H1): SRC_V2})
    path = Path(_write_fact(tmp_path))
    data = json.loads(path.read_text())
    data["latest"] = "0.61.0"
    path.write_text(json.dumps(data))
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(Script()),
        gate_fact=str(path),
    )
    assert any("is behind 0.61.0" in n for n in res.notes)
    assert gh.statuses[-1]["state"] == "success"
    assert "is behind 0.61.0" in gh.comments[0]["body"]


def test_the_base_branchs_pin_renders_and_the_heads_is_ignored(
    repo: Path, tmp_path: Path
):
    """The head pins 0.61.0 and the base 0.60.0: a fact rendered at the
    head's version is not used; without the base's lock there is no check."""
    gh = _gate_pr(
        GATE_H1,
        _diff_of(CONFORMANCE_WF, WF_OLD, WF_NEW),
        {(CONFORMANCE_WF, GATE_H1): WF_NEW},
    )
    head_pinned = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(Script()),
        gate_fact=_write_fact(
            tmp_path, mismatches={CONFORMANCE_WF: DRIFT}, version="0.61.0"
        ),
    )
    assert [f for f in state_of(head_pinned).findings if f.origin == "gate"] == []
    assert any(
        "not the version the pull request's base pins" in n for n in head_pinned.notes
    )
    no_base_lock = gate_mod.evaluate(
        _write_fact(tmp_path, name="f2.json", mismatches={CONFORMANCE_WF: DRIFT}),
        parse_unified_diff(_diff_of(CONFORMANCE_WF, WF_OLD, WF_NEW)),
        head=GATE_H1,
        base_lock_text=None,
    )
    assert no_base_lock.findings is None and len(no_base_lock.notes) == 1


def test_the_base_is_the_first_parent_of_the_test_merge(tmp_path: Path):
    """lens F-9faf14: the version rendered is the one the pull request's own
    base pins, not the default branch's. The gate job reads that base as the
    first parent of GitHub's test merge; anything that is not a merge commit
    gives no base."""
    import subprocess  # noqa: PLC0415

    repo_dir = tmp_path / "merge"
    base = _git_checkout(repo_dir, {"uv.lock": _conformance_lock()})
    vcs = [
        "git",
        "-C",
        str(repo_dir),
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@e",
        "-c",
        "commit.gpgsign=false",
    ]
    # Not a merge commit yet: no base.
    assert gate_mod.base_of_merge(repo_dir) == ""
    assert gate_mod.base_ref_output(repo_dir) == "base=\n"
    subprocess.run([*vcs, "checkout", "-q", "-b", "feature"], check=True)
    (repo_dir / "x.txt").write_text("x")
    subprocess.run([*vcs, "add", "-A"], check=True)
    subprocess.run([*vcs, "commit", "-q", "-m", "head"], check=True)
    subprocess.run([*vcs, "checkout", "-q", "-"], check=True)
    (repo_dir / "y.txt").write_text("y")
    subprocess.run([*vcs, "add", "-A"], check=True)
    subprocess.run([*vcs, "commit", "-q", "-m", "base moves"], check=True)
    tip = subprocess.run(
        [*vcs, "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()
    subprocess.run(
        [*vcs, "merge", "-q", "--no-ff", "-m", "merge", "feature"], check=True
    )
    assert gate_mod.base_of_merge(repo_dir) == tip != base
    assert gate_mod.base_ref_output(repo_dir) == f"base={tip}\n"
    assert gate_mod.base_of_merge(tmp_path / "absent") == ""


def test_a_truncated_index_reply_is_no_note_not_a_failed_job():
    """lens F-c632d5: `IncompleteRead` is not an OSError; a lookup that raises
    anything is "" (no note), never an exception out of the gate job."""
    import http.client  # noqa: PLC0415

    def truncated(url: str) -> bytes | None:
        raise http.client.IncompleteRead(b"partial")

    assert gate_mod.latest_release("https://pypi.org/simple", truncated) == ""


def test_the_latest_release_lookup_is_bounded_in_wall_time(
    monkeypatch: pytest.MonkeyPatch,
):
    """lens F-c0f74f: the version list's socket timeout bounds each operation,
    not the lookup: a reply that trickles in, or a name lookup that hangs, could
    outrun `LATEST_SECONDS`, which the gate job's budget counts as a total. The
    lookup gives up at `LATEST_SECONDS` of wall time, with no note."""
    import threading  # noqa: PLC0415

    monkeypatch.setattr(gate_mod, "LATEST_SECONDS", 0.2)
    release = threading.Event()

    def trickle(url: str) -> bytes:
        release.wait(5)  # a reply still arriving long after the bound
        return json.dumps({"versions": ["0.60.0"]}).encode()

    started = time.monotonic()
    try:
        assert gate_mod.latest_release("https://pypi.org/simple", trickle) == ""
        assert time.monotonic() - started < 2
    finally:
        release.set()
    # A reply inside the bound is read as before.
    assert gate_mod.latest_release("https://pypi.org/simple", trickle) == "0.60.0"


def test_a_gate_step_whose_output_cannot_be_written_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    """lens F-316c84: `gate-ref` and `gate-base` hand the refs of the later
    checkouts on through `$GITHUB_OUTPUT`, and `gate-fact` hands the review
    its fact file. A write that fails exits 1 and says so: the steps after it
    are skipped, no fact reaches the review, and the review says the check
    did not run. It is never a green step with its outputs missing."""
    import connector_reviewer.__main__ as cli  # noqa: PLC0415 - module under test

    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "missing" / "github_output"))
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"issue": {"number": 7, "pull_request": {}}}))
    ref = ["gate-ref", "--event-name", "issue_comment", "--event-path", str(event)]
    assert cli.main(ref) == 1
    assert "could not write the step output" in capsys.readouterr().err
    assert cli.main(["gate-base", "--merge-checkout", str(tmp_path / "absent")]) == 1
    assert "could not write the step output" in capsys.readouterr().err

    # The fact's directory cannot be made: a file stands where it would go.
    blocked = tmp_path / "blocked"
    blocked.write_text("")
    fact = blocked / "connector-reviewer-gate.json"
    argv = [
        "gate-fact",
        "--checkout",
        str(tmp_path / "absent"),
        "--venv",
        str(tmp_path / "venv"),
        "--base-checkout",
        str(tmp_path / "absent"),
        "--out",
        str(fact),
    ]
    assert cli.main(argv) == 1
    assert "could not write the gate fact" in capsys.readouterr().err
    # What the review then makes of it: no fact, so no finding, and a note.
    got = gate_mod.evaluate(str(fact), [], head="a" * 40, base_lock_text=None)
    assert got.findings is None
    assert got.notes == ["Gate-file check not made: the gate check did not run."]


def test_the_review_jobs_ref_steps_fail_when_their_output_cannot_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    """lens F-a7a6c0: `sdk-ref` and `base-ref` exit 1, saying what the review
    goes without, when `$GITHUB_OUTPUT` cannot be written, as the gate steps
    do. Both steps are `continue-on-error` in the review job, so the review
    still runs: with no `ref` the SDK checkout is skipped and the review says
    the SDK source is not available; with no `base` the app checkout takes its
    default ref and the review says it is off the base. Neither is a pass."""
    import connector_reviewer.__main__ as cli  # noqa: PLC0415 - module under test

    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "missing" / "github_output"))
    app = tmp_path / "app"
    app.mkdir()
    (app / "uv.lock").write_text(_lock('{ registry = "https://pypi.org/simple" }'))
    assert cli.main(["sdk-ref", "--root", str(app)]) == 1
    err = capsys.readouterr().err
    assert "could not write the step output" in err
    assert "without the SDK source" in err

    monkeypatch.setattr(cli, "GitHub", lambda repo: fake_github(base=_SHA_BASE))
    assert cli.main(["base-ref", "--repo", "o/r", "--pr", "7"]) == 1
    err = capsys.readouterr().err
    assert "could not write the step output" in err
    assert "off the base" in err


@pytest.mark.parametrize(
    "argv",
    [
        ["gate-ref", "--pr", "7; echo"],  # the number is an int or nothing
        ["gate-base"],  # --merge-checkout is required
        ["gate-fact", "--checkout", "h", "--venv", "v", "--base-checkout", "b"],
        ["gate-fact", "--checkout", "h", "--venv", "v", "--out", "f"],
        ["gate-fact", "--venv", "v", "--base-checkout", "b", "--out", "f"],
        ["gate-fact", "--checkout", "h", "--base-checkout", "b", "--out", "f"],
    ],
)
def test_the_gate_commands_refuse_bad_arguments(
    argv: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """lens F-85e2fb: argparse stops a gate command with exit 2 before it
    reads anything or writes an output."""
    import connector_reviewer.__main__ as cli  # noqa: PLC0415 - module under test

    out = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    with pytest.raises(SystemExit) as stop:
        cli.main(argv)
    assert stop.value.code == 2
    assert not out.exists()


def test_the_gate_ref_cli_writes_both_refs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    """lens F-85e2fb: `gate-ref` writes `ref=` and `merge=` from the event or
    `--pr`, both empty when there is no pull request, and exits 0 either way."""
    import connector_reviewer.__main__ as cli  # noqa: PLC0415 - module under test

    out = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"issue": {"number": 7, "pull_request": {}}}))
    argv = ["gate-ref", "--event-name", "issue_comment", "--event-path", str(event)]
    assert cli.main(argv) == 0
    assert out.read_text() == "ref=refs/pull/7/head\nmerge=refs/pull/7/merge\n"
    assert "gate-file check reads ref=refs/pull/7/head" in capsys.readouterr().out

    out.write_text("")
    assert cli.main(["gate-ref", "--pr", "9"]) == 0
    assert out.read_text() == "ref=refs/pull/9/head\nmerge=refs/pull/9/merge\n"

    # An issue, an unreadable event, or no event at all: empty refs, exit 0.
    for event_text in (json.dumps({"issue": {"number": 7}}), "not json"):
        event.write_text(event_text)
        out.write_text("")
        assert cli.main(argv) == 0
        assert out.read_text() == "ref=\nmerge=\n"
    out.write_text("")
    assert cli.main(["gate-ref"]) == 0
    assert out.read_text() == "ref=\nmerge=\n"
    capsys.readouterr()

    # Outside Actions (no $GITHUB_OUTPUT) the lines go to stdout.
    monkeypatch.delenv("GITHUB_OUTPUT")
    assert cli.main(["gate-ref", "--pr", "9"]) == 0
    assert capsys.readouterr().out.endswith(
        "ref=refs/pull/9/head\nmerge=refs/pull/9/merge\n"
    )


def test_the_gate_base_cli_writes_the_base_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    """lens F-85e2fb: `gate-base` writes `base=<40 hex>` for the merge
    checkout it is given, and `base=` (exit 0) when there is none."""
    import connector_reviewer.__main__ as cli  # noqa: PLC0415 - module under test

    out = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    merge = tmp_path / "gate-merge"
    seen: list[Path] = []

    def first_parent(path: Path) -> str:
        seen.append(path)
        return _SHA_BASE

    monkeypatch.setattr(gate_mod, "base_of_merge", first_parent)
    assert cli.main(["gate-base", "--merge-checkout", str(merge)]) == 0
    assert out.read_text() == f"base={_SHA_BASE}\n"
    assert seen == [merge]
    assert f"gate-file check base: base={_SHA_BASE}" in capsys.readouterr().out

    # No merge checkout (a pull request that conflicts has no merge ref).
    monkeypatch.undo()
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    out.write_text("")
    assert cli.main(["gate-base", "--merge-checkout", str(tmp_path / "absent")]) == 0
    assert out.read_text() == "base=\n"


def test_the_gate_fact_cli_writes_the_fact_and_exits_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    """lens F-85e2fb: `gate-fact` hands its paths to `make_fact`, writes the
    fact it returns (making the directory), and exits 0 whether the check was
    made or not: a check that cannot be made is a fact that says why."""
    import connector_reviewer.__main__ as cli  # noqa: PLC0415 - module under test

    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    fact_path = tmp_path / "gate-fact" / "connector-reviewer-gate.json"
    paths = ("gate-head", "gate-venv", "gate-base")
    argv = [
        "gate-fact",
        "--checkout",
        str(tmp_path / paths[0]),
        "--venv",
        str(tmp_path / paths[1]),
        "--base-checkout",
        str(tmp_path / paths[2]),
        "--out",
        str(fact_path),
    ]
    # Nothing checked out: an unavailable fact, made without a subprocess.
    assert cli.main(argv) == 0
    written = json.loads(fact_path.read_text())
    assert written == {
        "schema": 1,
        "status": "unavailable",
        "reason": "the pull request head was not checked out",
    }
    assert "gate-file check not made: the pull request head was not checked out" in (
        capsys.readouterr().out
    )

    calls: list[tuple[Path, ...]] = []
    made = {**_render_result(), "head": "a" * 40, "base": _SHA_BASE}

    def make_fact(checkout: Path, venv: Path, base_checkout: Path) -> dict[str, Any]:
        calls.append((checkout, venv, base_checkout))
        return made

    monkeypatch.setattr(gate_mod, "make_fact", make_fact)
    assert cli.main(argv) == 0
    assert calls == [tuple(tmp_path / p for p in paths)]
    assert json.loads(fact_path.read_text()) == made
    said = capsys.readouterr().out
    assert f"against conformance 0.60.0: {len(GATE_FILES)} checked" in said
    assert f"1 differ from the render ({CONFORMANCE_WF})" in said
