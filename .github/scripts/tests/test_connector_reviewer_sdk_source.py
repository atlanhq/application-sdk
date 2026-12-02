"""connector-reviewer: the SDK source at the version the app pins (FND-5331), and exempt dependency fixes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest
from _connector_reviewer_fixtures import *  # noqa: F403 - pytest collects the shared fixtures from here
from _connector_reviewer_support import (
    _SHA_BASE,
    COMMENT,
    DIFF,
    FLEET_DIR,
    RP01,
    SRC_V2,
    Script,
    _classify,
    _cli_review,
    _factory,
    _kind,
    _lock,
    _repo_principle,
    _review_script,
    cfg_for,
    fake_github,
    principles_of,
    response,
    state_of,
    tool_call,
)
from connector_reviewer import exempt as exempt_mod
from connector_reviewer import sdk_source as sdk_source_mod
from connector_reviewer import tools as tools_mod
from connector_reviewer.config import load_config
from connector_reviewer.github import GitHub
from connector_reviewer.index import Index, build_index
from connector_reviewer.review import (
    RunResult,
    run,
)
from connector_reviewer.tools import (
    SdkSource,
    Workspace,
    find_symbol,
    read_file,
    search_code,
)

# ---- the SDK source at the version the app pins (FND-5331) ------------------------------------

_SHA = "e633c5b1fb7d0a1b2c3d4e5f60718293a4b5c6d7"
# A pull request head commit, and the commit an other-SDK pin names.
_SHA_HEAD = "5e" * 20


@pytest.mark.parametrize(
    "lock, ref, label",
    [
        (_lock('{ registry = "https://pypi.org/simple" }'), "v3.40.0", "v3.40.0"),
        # The org's registry firewall that mirrors PyPI is a known registry too.
        (
            _lock(
                '{ registry = "https://factory.endorlabs.com/v1/namespaces/'
                'atlan.atlanhq/firewall/pypi/simple/" }',
                "3.58.1",
            ),
            "v3.58.1",
            "v3.58.1",
        ),
        # A release candidate is tagged as `v<version>` like a release.
        (
            _lock('{ registry = "https://pypi.org/simple" }', "0.1.1rc64"),
            "v0.1.1rc64",
            "v0.1.1rc64",
        ),
        # HTTPS's default port, spelled out, is the same server.
        (_lock('{ registry = "https://pypi.org:443/simple" }'), "v3.40.0", "v3.40.0"),
        # A git pin is the locked commit after `#`, whatever `rev=` names.
        (
            _lock(
                f'{{ git = "https://github.com/atlanhq/application-sdk.git?rev={_SHA}#{_SHA}" }}'
            ),
            _SHA,
            f"3.40.0 at commit {_SHA[:12]}",
        ),
        (
            _lock(
                f'{{ git = "https://github.com/atlanhq/application-sdk?branch=main#{_SHA}" }}'
            ),
            _SHA,
            f"3.40.0 at commit {_SHA[:12]}",
        ),
    ],
    ids=["release", "firewall-registry", "rc", "default-port", "git-rev", "git-branch"],
)
def test_the_sdk_pin_resolves_to_a_tag_or_a_commit(lock: str, ref: str, label: str):
    res = sdk_source_mod.resolve(lock)
    assert res.pin is not None and res.reason == ""
    assert (res.pin.ref, res.pin.label) == (ref, label)
    assert sdk_source_mod.step_output(res) == f"ref={ref}\nlabel={label}\n"


@pytest.mark.parametrize(
    "lock, why",
    [
        (
            'version = 1\n\n[[package]]\nname = "other"\nversion = "1.0.0"\n',
            "is not in uv.lock",
        ),
        ("version = 1\n", "is not in uv.lock"),
        ("[[package]\nname = ", "does not parse"),
        (_lock('{ editable = "." }'), "editable source"),
        (_lock('{ path = "../application-sdk" }'), "path source"),
        # Another repository's commit is not in atlanhq/application-sdk.
        (
            _lock(
                f'{{ git = "https://github.com/someone/application-sdk.git#{_SHA}" }}'
            ),
            "git source other than atlanhq/application-sdk",
        ),
        (
            _lock(
                f'{{ git = "https://github.com.evil.example/atlanhq/application-sdk#{_SHA}" }}'
            ),
            "git source other than",
        ),
        (
            _lock('{ git = "https://github.com/atlanhq/application-sdk?rev=main" }'),
            "no locked commit",
        ),
        (
            _lock(
                '{ git = "https://github.com/atlanhq/application-sdk#main;rm -rf /" }'
            ),
            "no locked commit",
        ),
        # No tag exists for a dev release or for anything that is not a version.
        (
            _lock('{ registry = "https://pypi.org/simple" }', "3.40.0.dev1"),
            "not a released version",
        ),
        (
            _lock('{ registry = "https://pypi.org/simple" }', "v3; echo"),
            "not a released version",
        ),
        (_lock("{ }"), "empty source"),
        # Another index could serve different contents under the same version.
        (
            _lock('{ registry = "https://firewall.example/pypi/simple/" }'),
            "not PyPI or its mirror",
        ),
        (
            _lock('{ registry = "http://pypi.org/simple" }'),
            "not PyPI or its mirror",
        ),
        (
            _lock('{ registry = "https://pypi.org.evil.example/simple" }'),
            "not PyPI or its mirror",
        ),
        # The known host on another port is another server (F-af93d5), and a
        # port that does not parse is no registry at all.
        (
            _lock('{ registry = "https://pypi.org:8443/simple" }'),
            "not PyPI or its mirror",
        ),
        (
            _lock('{ registry = "https://pypi.org:abc/simple" }'),
            "not PyPI or its mirror",
        ),
        # An unparseable git URL falls back instead of aborting the review.
        (
            _lock(
                '{ git = "https://[bad/atlanhq/application-sdk'
                '#e633c5b1fb7d0a1b2c3d4e5f60718293a4b5c6d7" }'
            ),
            "malformed",
        ),
        # Two different pins (a split resolution): which one runs is unknown.
        (
            _lock(
                '{ registry = "https://pypi.org/simple" }',
                extra='\n[[package]]\nname = "atlan-application-sdk"\nversion = "3.41.0"\n'
                'source = { registry = "https://pypi.org/simple" }\n',
            ),
            "more than one way",
        ),
    ],
    ids=[
        "absent",
        "no-packages",
        "malformed",
        "editable",
        "path",
        "other-repo",
        "lookalike-host",
        "git-no-commit",
        "git-bad-fragment",
        "dev-version",
        "junk-version",
        "empty-source",
        "unknown-registry",
        "http-registry",
        "lookalike-registry",
        "registry-other-port",
        "registry-bad-port",
        "malformed-git-url",
        "two-pins",
    ],
)
def test_an_unresolvable_sdk_pin_is_no_ref_and_says_why(lock: str, why: str):
    res = sdk_source_mod.resolve(lock)
    assert res.pin is None
    assert why in res.reason
    assert sdk_source_mod.step_output(res) == "ref=\nlabel=\n"


def test_the_sdk_ref_cli_writes_the_step_output_and_always_exits_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    import connector_reviewer.__main__ as cli  # noqa: PLC0415 - module under test

    out = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    app = tmp_path / "app"
    app.mkdir()
    (app / "uv.lock").write_text(_lock('{ registry = "https://pypi.org/simple" }'))
    assert cli.main(["sdk-ref", "--root", str(app)]) == 0
    assert out.read_text() == "ref=v3.40.0\nlabel=v3.40.0\n"
    assert "application-sdk pin: v3.40.0" in capsys.readouterr().out

    # No lock at all: an empty ref, so the workflow skips the checkout.
    out.write_text("")
    assert cli.main(["sdk-ref", "--root", str(tmp_path / "nowhere")]) == 0
    assert out.read_text() == "ref=\nlabel=\n"
    assert "SDK source not available: the app has no uv.lock" in capsys.readouterr().out


def _sdk_checkout(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A fake application-sdk checkout: `application_sdk/` and, beside it, files
    the tools must never reach. In its own pytest-managed directory, apart from
    `tmp_path`, which the `repo` fixture uses as the app's root: the app's own
    search must not see it."""
    base = tmp_path_factory.mktemp("sdk")
    root = base / "sdk-src"
    pkg = root / "application_sdk" / "outputs"
    pkg.mkdir(parents=True)
    (root / "application_sdk" / "__init__.py").write_text('"""SDK."""\n')
    (pkg / "__init__.py").write_text(
        "class ParquetOutput:\n"
        '    """Writes a dataframe as parquet under the output prefix."""\n\n'
        "    def write(self, df, *, chunk_size: int = 100_000) -> int:\n"
        '        """Returns the rows written; raises OutputError on an empty frame."""\n'
        "        if df.empty:\n"
        "            raise OutputError('empty')\n"
        "        return len(df)\n\n\n"
        "def publish(out: ParquetOutput, df) -> int:\n"
        "    return out.write(df)\n"
    )
    (root / "application_sdk" / ".env").write_text("PLACEHOLDER=1\n")
    (root / "application_sdk" / "deploy.pem").write_text("placeholder\n")
    (root / ".git").mkdir()
    (root / ".git" / "config").write_text("[core]\n")
    (root / "pyproject.toml").write_text("[project]\nname = 'outside'\n")
    (base / "outside.py").write_text("OUTSIDE = 1\n")
    return root


def _git(root: Path, *args: str) -> str:
    """git in `root`, isolated from the machine's own git configuration."""
    import os  # noqa: PLC0415
    import subprocess  # noqa: PLC0415

    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        env.pop(k, None)
    done = subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    return done.stdout.strip()


def _sdk_git_checkout(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """`_sdk_checkout` as a real git checkout, as actions/checkout leaves it:
    HEAD at the annotated tag `v3.40.0`, with an older commit tagged `v3.41.0`
    that HEAD is not at (FND-5316)."""
    root = _sdk_checkout(tmp_path_factory)
    import shutil  # noqa: PLC0415

    shutil.rmtree(root / ".git")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "older")
    _git(root, "tag", "-a", "v3.41.0", "-m", "older")
    (root / "application_sdk" / "__init__.py").write_text('"""SDK, newer."""\n')
    _git(root, "commit", "-q", "-am", "pinned")
    _git(root, "tag", "-a", "v3.40.0", "-m", "pinned")
    return root


def _sdk_ws(repo: Path, sdk_root: Path | None) -> Workspace:
    return Workspace(
        root=repo,
        head_text={},
        diffs={},
        index=build_index(repo),
        sdk=SdkSource(root=sdk_root, label="v3.40.0") if sdk_root else None,
    )


def test_the_tools_read_the_sdk_source_under_its_prefix(
    repo: Path, tmp_path: Path, tmp_path_factory: pytest.TempPathFactory
):
    ws = _sdk_ws(repo, _sdk_checkout(tmp_path_factory))

    text = read_file(ws, "sdk:application_sdk/outputs/__init__.py")
    assert text.startswith("File: sdk:application_sdk/outputs/__init__.py")
    assert "raise OutputError('empty')" in text

    hits = search_code(ws, "raise OutputError", "sdk:application_sdk/**")
    assert hits.splitlines() == [
        "sdk:application_sdk/outputs/__init__.py:7: raise OutputError('empty')"
    ]
    # Every hit can be handed back to read_file as it is.
    assert "OutputError" in read_file(ws, hits.split(":7:")[0])
    # Without the prefix, search and find stay inside the app.
    assert search_code(ws, "raise OutputError") == "No matches for 'raise OutputError'."

    found = find_symbol(ws, "sdk:ParquetOutput.write")
    assert "SDK source v3.40.0" in found
    assert "DEFINED sdk:application_sdk/outputs/__init__.py:4-8" in found
    assert "sdk:application_sdk/outputs/__init__.py:11  publish" in found
    # The app has no such symbol, and the reply points at the SDK.
    assert 'find_symbol(name="sdk:ParquetOutput")' in find_symbol(ws, "ParquetOutput")
    # The app's own lookups are unchanged.
    assert find_symbol(ws, "fetch").startswith("DEFINED app/storage/fetch.py")


@pytest.mark.parametrize(
    "path",
    [
        "sdk:application_sdk/../pyproject.toml",
        "sdk:../outside.py",
        "sdk:pyproject.toml",  # outside application_sdk/
        "sdk:/etc/hosts",
        "sdk:application_sdk/.env",
        "sdk:application_sdk/deploy.pem",
        "sdk:.git/config",
    ],
)
def test_the_sdk_tools_refuse_escapes_and_secret_paths(
    repo: Path, tmp_path: Path, path: str, tmp_path_factory: pytest.TempPathFactory
):
    ws = _sdk_ws(repo, _sdk_checkout(tmp_path_factory))
    assert read_file(ws, path).startswith("ERROR: cannot read")


def test_the_sdk_tools_refuse_symlinks_out_of_the_package(
    repo: Path, tmp_path: Path, tmp_path_factory: pytest.TempPathFactory
):
    root = _sdk_checkout(tmp_path_factory)
    pkg = root / "application_sdk"
    (pkg / "link.py").symlink_to(root.parent / "outside.py")
    (pkg / "linked_dir").symlink_to(root.parent, target_is_directory=True)
    ws = _sdk_ws(repo, root)

    assert read_file(ws, "sdk:application_sdk/link.py").startswith("ERROR")
    assert read_file(ws, "sdk:application_sdk/linked_dir/outside.py").startswith(
        "ERROR"
    )
    assert search_code(ws, "OUTSIDE", "sdk:") == "No matches for 'OUTSIDE'."
    assert ws.sdk is not None
    files = ws.sdk.files()
    assert files == [
        "application_sdk/__init__.py",
        "application_sdk/outputs/__init__.py",
    ]
    assert "No definition of 'OUTSIDE'" in find_symbol(ws, "sdk:OUTSIDE")


def test_without_the_sdk_source_the_prefix_says_so_and_nothing_else_changes(
    repo: Path,
):
    ws = _sdk_ws(repo, None)
    for reply in (
        read_file(ws, "sdk:application_sdk/outputs/__init__.py"),
        search_code(ws, "OutputError", "sdk:application_sdk/**"),
        find_symbol(ws, "sdk:ParquetOutput"),
    ):
        assert reply.startswith("ERROR: the application-sdk source is not available")
    assert (
        find_symbol(ws, "ParquetOutput")
        == "No definition of 'ParquetOutput' in the index."
    )


def test_the_sdk_index_is_built_once_and_only_when_asked(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
):
    ws = _sdk_ws(repo, _sdk_checkout(tmp_path_factory))
    built: list[str] = []
    real = tools_mod.index_source

    def counting(idx: Index, rel: str, src: str) -> None:
        built.append(rel)
        real(idx, rel, src)

    monkeypatch.setattr(tools_mod, "index_source", counting)
    read_file(ws, "sdk:application_sdk/outputs/__init__.py")
    search_code(ws, "OutputError", "sdk:application_sdk/**")
    assert built == []  # reads and searches never index the SDK
    find_symbol(ws, "sdk:ParquetOutput")
    find_symbol(ws, "sdk:publish")
    assert built == [
        "application_sdk/__init__.py",
        "application_sdk/outputs/__init__.py",
    ]


def test_the_sdk_index_stops_at_its_time_limit(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
):
    monkeypatch.setattr(tools_mod, "SDK_INDEX_SECONDS", -1.0)
    ws = _sdk_ws(repo, _sdk_checkout(tmp_path_factory))
    reply = find_symbol(ws, "sdk:ParquetOutput")
    assert "No definition of 'ParquetOutput'" in reply
    assert "partial: the index stopped at its time limit" in reply


def test_the_sdk_source_falls_back_with_a_reason(
    tmp_path: Path, tmp_path_factory: pytest.TempPathFactory
):
    checkout = _sdk_git_checkout(tmp_path_factory)

    # No lock: no pin, whatever is on disk.
    no_lock = sdk_source_mod.HeadLock(None, "the pull request head has no uv.lock")
    sdk, note = SdkSource.open(str(checkout), no_lock.resolution())
    assert sdk is None
    assert note == "SDK source not available: the pull request head has no uv.lock"

    pinned = sdk_source_mod.resolve(_lock('{ registry = "https://pypi.org/simple" }'))
    # A pin, but the checkout was skipped or failed: absent, or a .git only.
    failed = tmp_path / "failed"
    (failed / ".git").mkdir(parents=True)
    for missing in ("", str(tmp_path / "absent"), str(failed)):
        sdk, note = SdkSource.open(missing, pinned)
        assert sdk is None
        assert note == (
            "SDK source not available: no checkout of application-sdk at v3.40.0 "
            "(the ref may not exist)"
        )

    sdk, note = SdkSource.open(str(checkout), pinned)
    assert sdk is not None and note == ""
    assert sdk.label == "v3.40.0" and sdk.root == checkout.resolve()


@pytest.mark.parametrize(
    "version", ["3.41.0", "3.42.0"], ids=["tag-elsewhere", "no-such-tag"]
)
def test_the_sdk_source_is_used_only_when_the_checkout_is_at_the_pin(
    tmp_path_factory: pytest.TempPathFactory, version: str
):
    """FND-5316 (lens F-f65a20): a directory that holds application_sdk/ is not
    enough. The checkout must be at the commit the pin names (an annotated tag
    is peeled), or one SDK would be labelled as another."""
    checkout = _sdk_git_checkout(tmp_path_factory)
    pinned = sdk_source_mod.resolve(
        _lock('{ registry = "https://pypi.org/simple" }', version)
    )
    sdk, note = SdkSource.open(str(checkout), pinned)
    assert sdk is None
    assert note == (
        f"SDK source not available: the checkout is not at v{version}, the version "
        "the head under review pins"
    )
    # A commit pin is checked the same way.
    head = _git(checkout, "rev-parse", "HEAD")
    assert sdk_source_mod.checkout_at(checkout, head)
    assert sdk_source_mod.checkout_at(checkout, "v3.40.0")
    assert not sdk_source_mod.checkout_at(checkout, "f" * 40)
    # A fake checkout (no repository of its own) is never "at" anything.
    assert not sdk_source_mod.checkout_at(_sdk_checkout(tmp_path_factory), "v3.40.0")


def test_the_cli_passes_the_sdk_checkout_and_the_head_it_was_chosen_at(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    monkeypatch.delenv("CONNECTOR_REVIEWER_SDK_SOURCE", raising=False)
    monkeypatch.delenv("CONNECTOR_REVIEWER_SDK_HEAD", raising=False)
    # A local run without the flag or the variable: as before, no note.
    code, seen = _cli_review(monkeypatch, ["--root", str(repo)])
    assert code == 0
    assert seen["run"]["sdk_dir"] is None and seen["run"]["sdk_head"] == ""
    assert "SDK source not available: not configured" in capsys.readouterr().err

    # CI: the variables are set; the review opens the source itself.
    monkeypatch.setenv("CONNECTOR_REVIEWER_SDK_SOURCE", str(tmp_path / "sdk-src"))
    monkeypatch.setenv("CONNECTOR_REVIEWER_SDK_HEAD", _SHA_HEAD)
    code, seen = _cli_review(monkeypatch, ["--root", str(repo)])
    assert seen["run"]["sdk_dir"] == str(tmp_path / "sdk-src")
    assert seen["run"]["sdk_head"] == _SHA_HEAD
    code, seen = _cli_review(
        monkeypatch, ["--root", str(repo), "--sdk-source", "x", "--sdk-head", "y"]
    )
    assert (seen["run"]["sdk_dir"], seen["run"]["sdk_head"]) == ("x", "y")


# Two heads of one pull request: the head the workflow's resolve step read, and
# the head the review step reviews after a push in between.
_HEAD_A = "a1" * 20
_HEAD_B = "b2" * 20


def _sdk_review(
    repo: Path, checkout: Path, head: str, lock: str | None, sdk_head: str = ""
) -> tuple[RunResult, Any, Script]:
    """A review of `head`, whose uv.lock is `lock`, with the SDK checkout the
    workflow made at `sdk_head`."""
    gh = fake_github(
        head=head,
        diffs={("b0", head): DIFF},
        files={("app/storage/fetch.py", head): SRC_V2},
    )
    if lock is not None:
        gh.raw[("uv.lock", head)] = lock
    script = _review_script()
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(script),
        sdk_dir=str(checkout),
        sdk_head=sdk_head,
    )
    return res, gh, script


def test_the_review_labels_the_sdk_source_from_the_lock_of_the_head_it_reviews(
    repo: Path, tmp_path_factory: pytest.TempPathFactory
):
    """FND-5316: the default branch's lock named the wrong SDK for a pull
    request that pins another one. The review reads the lock at the head it
    reviews, and never falls back to the default branch's."""
    (repo / "uv.lock").write_text(
        _lock('{ registry = "https://pypi.org/simple" }', "3.58.1")
    )
    checkout = _sdk_git_checkout(tmp_path_factory)
    head_lock = _lock('{ registry = "https://pypi.org/simple" }', "3.40.0")
    res, gh, script = _sdk_review(repo, checkout, _HEAD_A, head_lock, _HEAD_A)
    assert res.notes == []
    assert (
        '<sdk_source version="v3.40.0">' in script.requests[0]["messages"][2]["content"]
    )
    assert ("uv.lock", _HEAD_A) in gh.raw_reads

    # The head has no lock: no SDK source, though the default branch has one.
    res, _, script = _sdk_review(repo, checkout, _HEAD_A, None, _HEAD_A)
    assert res.notes == [
        f"SDK source not available: the pull request head ({_HEAD_A[:9]}) has no "
        "uv.lock, or it could not be read"
    ]
    assert "<sdk_source" not in script.requests[0]["messages"][2]["content"]


def test_a_push_between_the_resolve_step_and_the_review_cannot_mislabel_the_sdk(
    repo: Path, tmp_path_factory: pytest.TempPathFactory
):
    """lens F-f65a20 / F-9e1332: the resolve step read head A, which pins
    v3.40.0, and the checkout is at v3.40.0. The pull request then moved to
    head B. When B pins another SDK, the checkout is not B's source, so the
    review runs without it and names both heads; when B pins the same SDK, the
    checkout is B's source too and is used."""
    checkout = _sdk_git_checkout(tmp_path_factory)
    moved = _lock('{ registry = "https://pypi.org/simple" }', "3.41.0")
    res, _, script = _sdk_review(repo, checkout, _HEAD_B, moved, _HEAD_A)
    assert res.notes == [
        "SDK source not available: the checkout is not at v3.41.0, the version the "
        f"head under review pins; the pull request moved from {_HEAD_A[:9]} to "
        f"{_HEAD_B[:9]} after the checkout's ref was chosen; `/review force` reviews "
        "with the right one"
    ]
    assert "<sdk_source" not in script.requests[0]["messages"][2]["content"]

    same = _lock('{ registry = "https://pypi.org/simple" }', "3.40.0")
    res, _, script = _sdk_review(repo, checkout, _HEAD_B, same, _HEAD_A)
    assert res.notes == []
    assert (
        '<sdk_source version="v3.40.0">' in script.requests[0]["messages"][2]["content"]
    )


class _HeadLockGitHub:
    """Just enough of `GitHub` for `sdk_source.head_lock`."""

    def __init__(self, lock: str | None, head: str = _SHA_HEAD):
        self.lock, self.head = lock, head
        self.reads: list[tuple[str, str]] = []

    def pr(self, number):
        return {"head": {"sha": self.head}}

    def raw_file_at(self, path, ref):
        self.reads.append((path, ref))
        return self.lock if ref == self.head else None


def test_the_sdk_ref_cli_reads_the_pull_request_heads_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    """FND-5316: `sdk-ref --repo` resolves the ref from the pull request head's
    uv.lock through the API, the pull request taken from the event."""
    import connector_reviewer.__main__ as cli  # noqa: PLC0415 - module under test

    fake = _HeadLockGitHub(_lock('{ registry = "https://pypi.org/simple" }', "3.34.3"))
    monkeypatch.setattr(cli, "GitHub", lambda repo: fake)
    out = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"issue": {"number": 7, "pull_request": {}}}))
    argv = ["sdk-ref", "--repo", "o/r", "--event-name", "issue_comment"]
    assert cli.main([*argv, "--event-path", str(event)]) == 0
    # The head it read is written too: the review names it if the pull request
    # has moved by the time it runs.
    assert out.read_text() == f"ref=v3.34.3\nlabel=v3.34.3\nhead={_SHA_HEAD}\n"
    assert fake.reads == [("uv.lock", _SHA_HEAD)]

    # The head has no lock, or it could not be read: an empty ref and the reason.
    fake.lock = None
    out.write_text("")
    assert cli.main([*argv, "--event-path", str(event)]) == 0
    assert out.read_text() == f"ref=\nlabel=\nhead={_SHA_HEAD}\n"
    assert "has no uv.lock, or it could not be read" in capsys.readouterr().out

    # An event that names no pull request: nothing is read.
    fake.reads.clear()
    event.write_text(json.dumps({"issue": {"number": 7}}))
    out.write_text("")
    assert cli.main([*argv, "--event-path", str(event)]) == 0
    assert out.read_text() == "ref=\nlabel=\n" and fake.reads == []


def test_the_base_ref_cli_writes_the_pull_requests_base_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    """FND-5316: the app was checked out at its default branch, whatever the
    pull request's base. `base-ref` reads the base commit through the API (the
    event of a comment does not carry it) and writes it for the checkout, only
    as 40 hex; anything else is an empty output, and the checkout falls back."""
    import connector_reviewer.__main__ as cli  # noqa: PLC0415 - module under test

    gh = fake_github(base=_SHA_BASE)
    monkeypatch.setattr(cli, "GitHub", lambda repo: gh)
    out = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"issue": {"number": 7, "pull_request": {}}}))
    argv = ["base-ref", "--repo", "o/r", "--event-name", "issue_comment"]
    assert cli.main([*argv, "--event-path", str(event)]) == 0
    assert out.read_text() == f"base={_SHA_BASE}\n"

    # Not a commit (a value that could break the output file), no pull request
    # in the event, or a failed read: an empty base, and still exit 0.
    for base in ("main\nref=evil", ""):
        gh.base = base
        out.write_text("")
        assert cli.main([*argv, "--event-path", str(event)]) == 0
        assert out.read_text() == "base=\n"
    assert "names no base commit" in capsys.readouterr().out
    gh.base = _SHA_BASE
    event.write_text(json.dumps({"issue": {"number": 7}}))
    out.write_text("")
    assert cli.main([*argv, "--event-path", str(event)]) == 0
    assert out.read_text() == "base=\n"

    class Down:
        def pr(self, n: int) -> Any:
            raise OSError("network")

    monkeypatch.setattr(cli, "GitHub", lambda repo: Down())
    assert cli.main(["base-ref", "--repo", "o/r", "--pr", "7"]) == 0
    assert "could not be read (OSError)" in capsys.readouterr().out


def test_the_review_says_when_the_app_checkout_is_not_at_the_base(repo: Path):
    """The review checks that the checkout it indexes is the pull request's
    base: a failed resolve falls back to the default ref, and the base can move
    between the resolve step and the review. Off the base, the review is
    incomplete and the head is not taken as reviewed, so no verdict read
    against other code can be green and the next `/review` redoes it. At the
    base, or with no git checkout (a local run), nothing changes."""
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    at = _git(repo, "rev-parse", "HEAD")

    def review(base: str) -> tuple[RunResult, Any]:
        gh = fake_github(base=base, diffs={(base, "h1"): DIFF})
        res = run(
            gh=gh,
            number=1,
            root=repo,
            cfg=cfg_for(repo),
            principles=principles_of(repo),
            # No finding: off the base this would otherwise be green.
            client_factory=_factory(Script()),
        )
        return res, gh

    res, gh = review(_SHA_BASE)
    assert (
        f"The app checkout is at {at[:9]}, not at this pull request's base "
        f"{_SHA_BASE[:9]}" in gh.comments[0]["body"]
    )
    assert gh.statuses[-1]["state"] == "error"
    assert state_of(res).reviewed_head == ""
    res, gh = review(at)
    assert "not at this pull request's base" not in gh.comments[0]["body"]
    assert gh.statuses[-1]["state"] == "success"
    assert state_of(res).reviewed_head == "h1"


def test_the_apps_principles_are_read_from_their_own_root(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
):
    """FND-5316: the code context is now the pull request's base, which the
    author chooses; the app's own principles still come from its default
    branch, a checkout of their own (`--principles-root`, or the variable),
    so the base cannot rewrite the principles the pull request is judged by.
    Without either, they are read from --root, as before."""
    monkeypatch.setenv("CONNECTOR_REVIEWER_PRINCIPLES_DIR", str(repo / FLEET_DIR))
    _repo_principle(repo, "rp01-count-assertions.md", RP01)  # in the base checkout
    default = tmp_path_factory.mktemp("default-branch")
    (default / ".github" / "connector-reviewer" / "principles").mkdir(parents=True)
    (
        default / ".github" / "connector-reviewer" / "principles" / "rp02-other.md"
    ).write_text(RP01.replace("RP01", "RP02"))
    code, seen = _cli_review(
        monkeypatch, ["--root", str(repo), "--principles-root", str(default)]
    )
    assert code == 0
    assert [p.id for p in seen["run"]["principles"].repo] == ["RP02"]
    monkeypatch.setenv("CONNECTOR_REVIEWER_PRINCIPLES_ROOT", str(default))
    code, seen = _cli_review(monkeypatch, ["--root", str(repo)])
    assert [p.id for p in seen["run"]["principles"].repo] == ["RP02"]
    monkeypatch.delenv("CONNECTOR_REVIEWER_PRINCIPLES_ROOT")
    code, seen = _cli_review(monkeypatch, ["--root", str(repo)])
    assert [p.id for p in seen["run"]["principles"].repo] == ["RP01"]


def test_the_head_lock_is_read_raw_so_a_large_lock_still_resolves():
    """The JSON contents reply carries no content past 1 MB, and an app's
    uv.lock gets that large: the lock is read with the raw media type."""
    seen: list[tuple[str, str, str]] = []
    big = _lock('{ registry = "https://pypi.org/simple" }') + "#" * 1_200_000

    def transport(method, path, body, accept):
        seen.append((method, path, accept))
        return 200, big

    gh = GitHub("o/r", token="t", transport=transport)
    assert gh.raw_file_at("uv.lock", _SHA_HEAD) == big
    assert seen == [
        (
            "GET",
            f"/repos/o/r/contents/uv.lock?ref={_SHA_HEAD}",
            "application/vnd.github.raw",
        )
    ]
    lock = sdk_source_mod.head_lock(cast(Any, _HeadLockGitHub(big)), 7)
    assert lock.resolution().pin is not None

    def missing(method, path, body, accept):
        return 404, '{"message": "Not Found"}'

    assert (
        GitHub("o/r", token="t", transport=missing).raw_file_at("uv.lock", "x") is None
    )


def test_the_api_package_alone_resolves_to_the_same_release_tag():
    """`atlan-application-sdk-api` ships from this repository at the SDK's own
    tag (docs/standards/api-distribution.md), so a lock that has only it still
    points `sdk:` at `application_sdk/` at the right tag."""
    lock = _lock('{ registry = "https://pypi.org/simple" }', "3.58.1").replace(
        'name = "atlan-application-sdk"', 'name = "atlan-application-sdk-api"'
    )
    res = sdk_source_mod.resolve(lock)
    assert res.pin is not None
    assert (res.pin.ref, res.pin.package) == ("v3.58.1", "atlan-application-sdk-api")
    # With both, the SDK itself is the pin.
    both = _lock('{ registry = "https://pypi.org/simple" }', "3.58.1") + (
        '\n[[package]]\nname = "atlan-application-sdk-api"\nversion = "3.58.1"\n'
        'source = { registry = "https://pypi.org/simple" }\n'
    )
    pin = sdk_source_mod.resolve(both).pin
    assert pin is not None and pin.package == "atlan-application-sdk"


# A pyproject.toml shaped like a server package that pins an Atlan SDK which
# does not ship from application-sdk, by a direct git reference (so it is in no
# uv.lock): the shape a replayed pull request had.
_SERVER_PYPROJECT = f"""\
[project]
name = "atlan-example-server"
version = "0.1.0"
dependencies = [
    "atlan-server-sdk[sql,aws] @ git+https://github.com/atlanhq/server-sdk.git@{_SHA_HEAD}",
    "pymysql>=1.1.1",
]

[project.optional-dependencies]
workflow = [
    "atlan-server-sdk[workflow] @ git+https://github.com/atlanhq/server-sdk.git@{_SHA_HEAD}",
]
dev = ["atlan-application-sdk-conformance>=0.17.0"]
"""


def test_an_atlan_sdk_that_does_not_ship_from_application_sdk_is_named():
    """FND-5316: an app calling `atlan-server-sdk` was reviewed against
    application-sdk source. `sdk:` cannot read that package, so the prompt says
    which package and version the app pins and that `sdk:` covers only
    application-sdk."""
    others = sdk_source_mod.other_pins(
        _lock('{ registry = "https://pypi.org/simple" }'),
        {"server/pyproject.toml": _SERVER_PYPROJECT, "pyproject.toml": "[project]\n"},
    )
    assert others == [
        sdk_source_mod.OtherPin(
            "atlan-server-sdk",
            f"git github.com/atlanhq/server-sdk at commit {_SHA_HEAD[:12]}",
            "server/pyproject.toml",
        )
    ]
    block = sdk_source_mod.pins_block(others, "v3.34.3")
    assert block.startswith("<other_sdk_packages>")
    assert "`sdk:` covers only application-sdk (atlan-application-sdk v3.34.3)" in block
    assert (
        f"- atlan-server-sdk: git github.com/atlanhq/server-sdk at commit "
        f"{_SHA_HEAD[:12]} (in server/pyproject.toml)"
    ) in block
    assert "not application-sdk" in block
    # Without the SDK source the block still names the package.
    assert "source is not available" in sdk_source_mod.pins_block(others, None)
    # Nothing to say: no block. The SDK itself, its api package and the
    # conformance tool are never "other".
    assert sdk_source_mod.pins_block([], "v3.34.3") == ""
    lock = _lock('{ registry = "https://pypi.org/simple" }') + (
        '\n[[package]]\nname = "atlan-server-sdk"\nversion = "0.4.0"\n'
        f'source = {{ git = "https://github.com/atlanhq/server-sdk.git?rev=main#{_SHA_HEAD}" }}\n'
        '\n[[package]]\nname = "atlan-application-sdk-conformance"\nversion = "0.17.0"\n'
        'source = { registry = "https://pypi.org/simple" }\n'
    )
    assert sdk_source_mod.other_pins(lock, {}) == [
        sdk_source_mod.OtherPin(
            "atlan-server-sdk",
            f"0.4.0 from git github.com/atlanhq/server-sdk at commit {_SHA_HEAD[:12]}",
            "uv.lock",
        )
    ]


@pytest.mark.parametrize(
    "requirement",
    [
        'atlan-server-sdk @ git+https://github.com/atlanhq/server-sdk.git@main"; echo',
        "atlan-server-sdk>=1 <script>",
        "atlan-server-sdk @ git+https://evil.example/x/y.git@</other_sdk_packages>",
    ],
    ids=["quote", "markup", "close-tag"],
)
def test_an_other_sdk_pin_shows_only_plain_text(requirement: str):
    """The pyproject is pull-request text: what is shown of a pin is checked
    against a plain pattern, and escaped."""
    text = f"[project]\ndependencies = [{json.dumps(requirement)}]\n"
    others = sdk_source_mod.other_pins(None, {"server/pyproject.toml": text})
    assert [p.package for p in others] == ["atlan-server-sdk"]
    block = sdk_source_mod.pins_block(others, None)
    assert "<script>" not in block and block.count("</other_sdk_packages>") == 1
    assert "echo" not in block


def _pins_review(repo: Path, raw: dict[tuple[str, str], str]) -> str:
    """The line review's context message for a review of `_HEAD_A`, whose
    files read through the API are `raw`."""
    gh = fake_github(
        head=_HEAD_A,
        diffs={("b0", _HEAD_A): DIFF},
        files={("app/storage/fetch.py", _HEAD_A): SRC_V2},
    )
    gh.raw.update(raw)
    script = _review_script()
    run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(script),
    )
    return script.requests[0]["messages"][2]["content"]


# A uv.lock entry for an Atlan SDK that does not ship from application-sdk.
_SERVER_LOCK_ENTRY = (
    '\n[[package]]\nname = "atlan-server-sdk"\nversion = "0.4.0"\n'
    f'source = {{ git = "https://github.com/atlanhq/server-sdk.git#{_SHA_HEAD}" }}\n'
)


def test_the_line_review_is_told_about_an_sdk_it_cannot_read(repo: Path):
    """The block reaches the line review's context message whether or not the
    SDK source is there, read at the head under review, and a review of an app
    that pins no other Atlan SDK sends the prompt it always did."""
    (repo / "server").mkdir()
    (repo / "server" / "pyproject.toml").write_text("[project]\nname = 's'\n")
    # The head's server/pyproject.toml pins it, whatever the checkout's says.
    msg = _pins_review(repo, {("server/pyproject.toml", _HEAD_A): _SERVER_PYPROJECT})
    assert "<other_sdk_packages>" in msg
    assert "- atlan-server-sdk: git github.com/atlanhq/server-sdk" in msg
    # The head's lock pins it.
    lock = _lock('{ registry = "https://pypi.org/simple" }') + _SERVER_LOCK_ENTRY
    msg = _pins_review(repo, {("uv.lock", _HEAD_A): lock})
    assert "- atlan-server-sdk: 0.4.0 from git github.com/atlanhq/server-sdk" in msg

    (repo / "server" / "pyproject.toml").unlink()
    assert "<other_sdk_packages>" not in _pins_review(repo, {})


def test_the_other_sdk_block_never_reads_the_default_branchs_files(repo: Path):
    """lens F-d40fdc: the checkout is the default branch. When the head's lock
    cannot be read, nothing comes from a lock, and a pyproject.toml is read at
    the head: the checkout's pins are not the pull request's."""
    (repo / "uv.lock").write_text(
        _lock('{ registry = "https://pypi.org/simple" }') + _SERVER_LOCK_ENTRY
    )
    (repo / "server").mkdir()
    (repo / "server" / "pyproject.toml").write_text(_SERVER_PYPROJECT)
    msg = _pins_review(
        repo, {("server/pyproject.toml", _HEAD_A): "[project]\nname = 's'\n"}
    )
    assert "<other_sdk_packages>" not in msg


def test_a_review_without_the_sdk_source_runs_as_before_and_says_so(repo: Path):
    note = "SDK source not available: the app has no uv.lock"
    gh = fake_github()
    script = _review_script()
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(script),
        sdk=None,
        sdk_note=note,
    )
    assert res.action == "reviewed" and not res.incomplete and not res.failed
    assert res.notes == [note]
    assert f"> ℹ️ {note}" in gh.comments[0]["body"]
    assert [f.title for f in state_of(res).findings] == ["decode() on a None result"]
    # The prompt is the one a review without the SDK source always sent.
    sent = script.requests[0]["messages"]
    assert "<sdk_source" not in sent[2]["content"]
    assert "sdk:" not in sent[0]["content"]


def test_a_review_reads_the_sdk_source_when_the_model_asks(
    repo: Path, tmp_path: Path, tmp_path_factory: pytest.TempPathFactory
):
    """A scripted review: the model reads an SDK file through the prefix, and
    the file's text comes back to it as the tool reply."""
    sdk = SdkSource(root=_sdk_checkout(tmp_path_factory), label="v3.40.0")
    script = Script(
        response(
            [
                tool_call(
                    "read_file",
                    {"file_path": "sdk:application_sdk/outputs/__init__.py"},
                )
            ]
        ),
        response(
            [
                tool_call("code_comment", {"comments": [COMMENT]}),
                tool_call("task_done", {"state": "DONE"}, 1),
            ]
        ),
        response([tool_call("approve_all_comments", {})]),
    )
    gh = fake_github()
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(script),
        sdk=sdk,
    )
    assert res.action == "reviewed" and not res.failed and res.notes == []
    context_msg = script.requests[0]["messages"][2]["content"]
    assert '<sdk_source version="v3.40.0">' in context_msg
    assert 'read_file(file_path="sdk:application_sdk/<path>.py")' in context_msg
    tool_reply = script.requests[1]["messages"][-1]
    assert tool_reply["role"] == "tool"
    assert tool_reply["content"].startswith(
        "File: sdk:application_sdk/outputs/__init__.py"
    )
    assert "raise OutputError('empty')" in tool_reply["content"]
    assert [f.title for f in state_of(res).findings] == ["decode() on a None result"]


@pytest.mark.parametrize(
    "version",
    [r"3.40.0\nref=main\nlabel=x", r"3.40.0\" onload=\"x", "3.40.0 <b>"],
    ids=["newline", "quote", "markup"],
)
def test_a_git_pins_version_never_reaches_the_step_output_or_the_prompt(
    version: str, tmp_path: Path
):
    """The ref of a git pin is the commit, checked against a pattern; its
    version is only shown. A TOML string can hold a newline or a quote, so a
    version outside the safe characters is left out of the label: it can add no
    line to $GITHUB_OUTPUT and cannot close the prompt's attribute."""
    lock = _lock(
        f'{{ git = "https://github.com/atlanhq/application-sdk.git#{_SHA}" }}',
        version,
    )
    res = sdk_source_mod.resolve(lock)
    assert res.pin is not None and res.pin.ref == _SHA
    assert res.pin.label == f"commit {_SHA[:12]}"
    assert sdk_source_mod.step_output(res) == (
        f"ref={_SHA}\nlabel=commit {_SHA[:12]}\n"
    )
    # A label set by hand is escaped in the prompt all the same.
    block = SdkSource(root=tmp_path, label='x" injected="1').prompt_block()
    assert '<sdk_source version="x&quot; injected=&quot;1">' in block


def test_an_sdk_search_past_the_file_cap_says_it_is_partial(
    repo: Path,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
):
    """lens F-4b844c: a miss in a file past the cap is not a real miss. The
    search and the lookup say the SDK source is partial instead of reporting a
    clean miss."""
    monkeypatch.setattr(tools_mod, "SDK_MAX_FILES", 1)
    ws = _sdk_ws(repo, _sdk_checkout(tmp_path_factory))
    out = search_code(ws, "no-such-text-anywhere", path_glob="sdk:application_sdk/**")
    assert "No matches" in out
    assert "the SDK source is partial: it lists only the first 1 files" in out


# ---- the vulnerability agent's dependency fixes are exempt (FND-5321) ---------------

VULN = "connectivity-ai[bot]"


@pytest.mark.parametrize(
    "paths",
    [
        ["uv.lock"],
        ["uv.lock", "pyproject.toml"],
        [
            "uv.lock",
            "contract/PklProject",
            "contract/PklProject.deps.json",
            "contract_schema.lock.json",
        ],
    ],
)
def test_a_vulnerability_agent_dependency_fix_is_exempt(paths):
    found = _classify(
        author=VULN,
        head_ref="vuln-agent/fix-deps",
        commit_authors=[VULN, VULN],
        paths=paths,
    )
    assert found is not None and found.kind == exempt_mod.DEPENDENCY
    assert VULN in found.why and "vuln-agent/fix-deps" in found.why


@pytest.mark.parametrize(
    "near_miss",
    [
        # The same App's code pull requests stay reviewed.
        {"head_ref": "conformance/fix-l010"},
        {"head_ref": "fix/null-port"},
        {"head_ref": "ca/refactor"},
        # A vuln branch that carries code is reviewed.
        {"paths": ["uv.lock", "app/client.py"]},
        {"paths": ["uv.lock", "app/pyproject.toml.bak"]},
        # A person pushed onto the branch, or the commit list could not be read.
        {"commit_authors": [VULN, "dev"]},
        {"commit_authors": []},
        {"paths": []},
        # Someone else on the vuln branch prefix.
        {"author": "dev", "commit_authors": ["dev"]},
    ],
)
def test_a_vulnerability_agent_pr_that_is_not_only_dependencies_is_reviewed(near_miss):
    given = {
        "author": VULN,
        "head_ref": "vuln-agent/fix-deps",
        "commit_authors": [VULN],
        "paths": ["uv.lock"],
    }
    assert _kind(**(given | near_miss)) is None


def test_the_vuln_lists_come_from_the_config():
    shipped = load_config(Path(__file__).resolve().parents[2] / "connector-reviewer")
    assert shipped.exempt.vuln_bots == [VULN]
    assert shipped.exempt.vuln_branches == ["vuln-agent/"]
    assert "uv.lock" in shipped.exempt.dependency_files


# ---- the gate-file fact (FND-5325) ---------------------------------------------------
