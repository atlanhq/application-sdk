"""Tests for .github/scripts/pkl_census.py.

Parsing, resolution and classification run on in-memory files. The GitHub
stages stub ``_gh.run``, the single subprocess seam, so the real retry and
parsing logic runs.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import _gh
import pkl_census as pc
import pytest

CANON = "package://atlanhq.github.io/application-sdk/contracts/app-contract-toolkit"
ARCHIVED = "package://atlanhq.github.io/app-contract-toolkit/app-contract-toolkit"


def project(uri: str = f"{CANON}@0.39.2") -> str:
    return f'amends "pkl:Project"\ndependencies {{\n  ["app-contract-toolkit"] {{ uri = "{uri}" }}\n}}\n'


def classify(files: dict[str, str]) -> pc.Classification:
    return pc.classify(pc.facts_from_files(files))


# --- parser -----------------------------------------------------------------


def test_a_double_slash_inside_a_package_uri_is_not_a_comment() -> None:
    text = f'amends "{CANON}@0.39.2#/NativeApp.pkl" // trailing comment\n'
    assert pc.parse_header(text).amends == f"{CANON}@0.39.2#/NativeApp.pkl"


def test_comments_hide_amends_and_imports() -> None:
    text = (
        '// amends "@app-contract-toolkit/NativeApp.pkl"\n'
        '/* import "@app-contract-toolkit/Config.pkl" */\n'
        'amends "@app-contract-toolkit/App.pkl"\n'
        'name = "x" // import "@app-contract-toolkit/Renderers.pkl"\n'
    )
    header = pc.parse_header(text)
    assert header.amends == "@app-contract-toolkit/App.pkl"
    assert header.imports == ()


def test_a_comment_marker_inside_a_multiline_string_is_kept() -> None:
    text = 'amends "@app-contract-toolkit/App.pkl"\nx = """\n// not a comment\n"""\n'
    assert "// not a comment" in pc.strip_comments(text)


def test_pkl_project_dependencies_and_package_name() -> None:
    text = (
        project()
        + 'package {\n  name = "app-contract-toolkit"\n  version = "1.0.0"\n}\n'
    )
    parsed = pc.parse_pkl_project(text)
    assert parsed.deps == {"app-contract-toolkit": f"{CANON}@0.39.2"}
    assert parsed.package_name == "app-contract-toolkit"


@pytest.mark.parametrize(
    ("uri", "source", "version"),
    [
        (f"{CANON}@0.39.2", "canonical", "0.39.2"),
        (f"{ARCHIVED}@0.3.4", "archived-repo", "0.3.4"),
        (f"{CANON}@0.39.2#/App.pkl", "canonical", "0.39.2"),
        ("package://example.com/other@1.0.0", "other", "1.0.0"),
    ],
)
def test_toolkit_source_and_version(uri: str, source: str, version: str) -> None:
    assert pc.toolkit_source(uri) == source
    assert pc.uri_version(uri) == version


# --- the six legacy shapes -----------------------------------------------------


@pytest.mark.parametrize(
    ("contract", "base"),
    [
        ('amends "@app-contract-toolkit/NativeApp.pkl"\n', "NativeApp.pkl"),
        (f'amends "{CANON}@0.39.2#/NativeApp.pkl"\n', "NativeApp.pkl"),
        (
            'import "@app-contract-toolkit/NativeApp.pkl" as NA\n'
            'entry = (NA) {\n  appName = "x"\n}\n',
            "NativeApp.pkl",
        ),
        ('amends "@app-contract-toolkit/Credential.pkl"\n', "Credential.pkl"),
        ('extends "@app-contract-toolkit/Config.pkl"\n', "Config.pkl"),
        ('import "@app-contract-toolkit/NativeAppBundle.pkl"\nx = 1\n', None),
    ],
    ids=[
        "amends-dep",
        "amends-package-uri",
        "import-as-then-instantiate",
        "amends-credential",
        "extends-config",
        "imports-bundle",
    ],
)
def test_each_legacy_shape_classifies_as_legacy(
    contract: str, base: str | None
) -> None:
    result = classify({"contract/PklProject": project(), "contract/app.pkl": contract})
    assert result.classification == pc.LEGACY
    assert result.bases == ([base] if base else [])


def test_default_import_name_is_the_file_stem() -> None:
    contract = (
        'import "@app-contract-toolkit/NativeApp.pkl"\n'
        'entry = (NativeApp) { appName = "x" }\n'
    )
    result = classify({"contract/PklProject": project(), "contract/app.pkl": contract})
    assert result.bases == ["NativeApp.pkl"]
    assert result.k001_shape


def test_an_import_that_is_never_instantiated_is_not_a_base() -> None:
    contract = 'import "@app-contract-toolkit/Widgets.pkl" as W\nx = W.TextInput\n'
    result = classify({"contract/PklProject": project(), "contract/w.pkl": contract})
    assert result.bases == []
    assert result.classification == pc.NO_TOOLKIT_BASE


# --- resolution ----------------------------------------------------------------


def test_a_local_amends_chain_resolves_to_the_toolkit_base() -> None:
    files = {
        "contract/PklProject": project(),
        "contract/app.pkl": 'amends "base/smus.pkl"\n',
        "contract/base/smus.pkl": 'amends "../shared.pkl"\n',
        "contract/shared.pkl": 'amends "@app-contract-toolkit/App.pkl"\n',
    }
    result = classify(files)
    assert result.classification == pc.APP_PKL
    assert result.bases == ["App.pkl"]


def test_a_local_chain_ending_at_a_legacy_base_is_legacy() -> None:
    files = {
        "contract/PklProject": project(),
        "contract/app.pkl": 'amends "inner.pkl"\n',
        "contract/inner.pkl": 'amends "@app-contract-toolkit/NativeApp.pkl"\n',
    }
    assert classify(files).classification == pc.LEGACY


def test_a_local_amends_cycle_terminates() -> None:
    files = {
        "contract/PklProject": project(),
        "contract/a.pkl": 'amends "b.pkl"\n',
        "contract/b.pkl": 'amends "a.pkl"\n',
    }
    assert classify(files).classification == pc.NO_TOOLKIT_BASE


def test_classification_is_by_resolved_base_not_file_name() -> None:
    # A file named App.pkl amending an unrelated toolkit is not an app contract.
    files = {
        "typedefs/PklProject": project("package://example.com/typedef-toolkit@1.0.0"),
        "typedefs/App.pkl": 'amends "@typedef-toolkit/Model.pkl"\n',
    }
    assert classify(files).classification == pc.NOT_APP_CONTRACT
    # And a file named app.pkl amending a legacy base is legacy.
    files = {
        "contract/PklProject": project(),
        "contract/app.pkl": 'amends "@app-contract-toolkit/NativeApp.pkl"\n',
    }
    assert classify(files).classification == pc.LEGACY


def test_dependency_alias_resolves_through_the_nearest_pkl_project() -> None:
    # The same alias maps to the toolkit in one project and to something else
    # in another.
    files = {
        "contract/PklProject": project(),
        "contract/app.pkl": 'amends "@app-contract-toolkit/App.pkl"\n',
        "docs/v1/providers/example/PklProject": project(f"{ARCHIVED}@0.3.4"),
        "docs/v1/providers/example/app.pkl": 'amends "@app-contract-toolkit/NativeAppBundle.pkl"\n',
    }
    result = classify(files)
    assert result.classification == pc.MIXED
    assert result.bases == ["App.pkl", "NativeAppBundle.pkl"]
    assert (result.toolkit_source, result.toolkit_version) == ("canonical", "0.39.2")


def test_toolkit_source_repo_wins_over_its_fixtures() -> None:
    files = {
        "contract-toolkit/src/PklProject": 'amends "pkl:Project"\npackage {\n  name = "app-contract-toolkit"\n}\n',
        "contract-toolkit/src/App.pkl": "module App\n",
        "tests/PklProject": project(),
        "tests/fixture.pkl": 'amends "@app-contract-toolkit/NativeApp.pkl"\n',
    }
    assert classify(files).classification == pc.TOOLKIT_SOURCE


def test_a_repo_without_pkl_files() -> None:
    assert classify({}).classification == pc.NO_PKL


# --- records and diff ------------------------------------------------------------


def record(
    cls: str, version: str | None = "0.39.2", scope: str = pc.IN_SCOPE
) -> pc.RepoRecord:
    return pc.RepoRecord(scope, False, cls, [], "canonical", version)


def test_record_key_hashes_off_fleet_names_only() -> None:
    assert pc.record_key("atlan-x-app", pc.IN_SCOPE) == "atlan-x-app"
    key = pc.record_key("some-repo", pc.OFF_FLEET)
    assert key.startswith("sha256:") and "some-repo" not in key
    assert key == pc.record_key("some-repo", pc.OFF_FLEET)


def test_diff_lists_changed_added_removed_and_unknown() -> None:
    baseline = {
        "a": record(pc.LEGACY),
        "b": record(pc.APP_PKL),
        "c": record(pc.APP_PKL),
        "d": record(pc.APP_PKL),
        "e": record(pc.NO_PKL, None),
    }
    live = {
        "a": record(pc.APP_PKL),
        "b": record(pc.APP_PKL, "1.0.0"),
        "c": record(pc.UNKNOWN, None),
        "e": record(pc.NO_PKL, None),
        "f": record(pc.LEGACY),
    }
    diff = pc.diff_records(baseline, live, {"a": "repo-a"})
    assert diff.changed == [
        ("repo-a", "classification", "legacy -> app-pkl"),
        ("b", "toolkit_version", "0.39.2 -> 1.0.0"),
    ]
    assert diff.added == [("f", pc.LEGACY)]
    assert diff.removed == [("d", pc.APP_PKL)]
    # An unreadable repo is unknown, never a change of classification.
    assert diff.unknown == ["c"]


def test_committed_baseline_loads_and_carries_no_paths_or_owners() -> None:
    raw = pc.BASELINE_PATH.read_text(encoding="utf-8")
    baseline = pc.load_baseline(pc.BASELINE_PATH)
    assert json.loads(raw)["scan_date"] == "2026-11-27"
    in_scope = [r for r in baseline.values() if r.scope == pc.IN_SCOPE]
    assert len(in_scope) == 120  # 119 fleet repos + atlan-app-template
    active_legacy = [
        r
        for r in baseline.values()
        if not r.archived and r.classification in (pc.LEGACY, pc.MIXED)
    ]
    assert len(active_legacy) == 5
    for key, rec in baseline.items():
        assert "/" not in key and "@" not in key
        assert rec.scope == pc.IN_SCOPE or key.startswith("sha256:")
    assert "docs/" not in raw and "@atlanhq" not in raw


# --- GitHub stages (gh stubbed at _gh.run) ----------------------------------------


class FakeGh:
    """Answers ``gh`` calls by the first matching argument prefix."""

    def __init__(self, answers: dict[str, object]) -> None:
        self.answers = answers
        self.calls: list[list[str]] = []

    def __call__(
        self, cmd: list[str], *, input: str | None, timeout: float
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append(cmd)
        joined = " ".join(cmd)
        for needle, answer in self.answers.items():
            if needle in joined:
                if isinstance(answer, tuple):
                    code, err = answer
                    return subprocess.CompletedProcess(
                        cmd, int(str(code)), "", str(err)
                    )
                body = answer(cmd) if callable(answer) else answer
                return subprocess.CompletedProcess(cmd, 0, json.dumps(body), "")
        return subprocess.CompletedProcess(cmd, 1, "", "gh: Not Found (HTTP 404)")


def _graphql_blobs(texts: dict[str, str]) -> object:
    def answer(cmd: list[str]) -> object:
        oids = dict(a.split("=", 1) for a in cmd if re.match(r"^o\d+=", a))
        repo = {
            f"b{k[1:]}": {"text": texts[sha], "isTruncated": False}
            for k, sha in oids.items()
        }
        return {"data": {"repository": repo}}

    return answer


SHA_APP = "a" * 40
SHA_PROJ = "b" * 40
SHA_LEGACY = "c" * 40


def _fake_org(monkeypatch: pytest.MonkeyPatch) -> FakeGh:
    texts = {
        SHA_APP: 'amends "@app-contract-toolkit/App.pkl"\n',
        SHA_PROJ: project(),
        SHA_LEGACY: 'amends "@app-contract-toolkit/NativeApp.pkl"\n',
    }
    fake = FakeGh(
        {
            "repo list": [
                {"name": "atlan-one-app", "isArchived": False, "isEmpty": False},
                {"name": "atlan-two-app", "isArchived": False, "isEmpty": False},
                {"name": "old-thing", "isArchived": True, "isEmpty": False},
                {"name": "blank", "isArchived": False, "isEmpty": True},
                {"name": "broken", "isArchived": False, "isEmpty": False},
            ],
            "orgs/atlanhq": {"public_repos": 3, "owned_private_repos": 4},
            "atlan-one-app/git/trees": {
                "tree": [
                    {"type": "blob", "path": "contract/app.pkl", "sha": SHA_APP},
                    {"type": "blob", "path": "contract/PklProject", "sha": SHA_PROJ},
                    {"type": "blob", "path": "README.md", "sha": "d" * 40},
                ]
            },
            "atlan-two-app/git/trees": {
                "tree": [{"type": "blob", "path": "main.py", "sha": "e" * 40}]
            },
            "old-thing/git/trees": {
                "truncated": True,
                "tree": [
                    {"type": "blob", "path": "contract/app.pkl", "sha": SHA_LEGACY},
                    {"type": "blob", "path": "contract/PklProject", "sha": SHA_PROJ},
                ],
            },
            "broken/git/trees": (1, "gh: Server Error (HTTP 502)"),
            "graphql": _graphql_blobs(texts),
        }
    )
    monkeypatch.setattr(_gh, "run", fake)
    return fake


def test_full_scan_from_a_clean_cache(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake = _fake_org(monkeypatch)
    fleet = tmp_path / "fleet.json"
    fleet.write_text(
        json.dumps(
            [{"repo": "atlanhq/atlan-one-app"}, {"repo": "atlanhq/atlan-two-app"}]
        )
    )
    report, records, labels = pc.run_census(tmp_path / "cache", fleet)

    by_name = {labels[k]: r for k, r in records.items()}
    assert by_name["atlan-one-app"].classification == pc.APP_PKL
    assert by_name["atlan-two-app"].classification == pc.NO_PKL
    assert by_name["old-thing"].classification == pc.LEGACY
    assert by_name["old-thing"].archived and by_name["old-thing"].scope == pc.OFF_FLEET
    assert by_name["broken"].classification == pc.UNKNOWN
    assert by_name[pc.TEMPLATE_REPO].classification == pc.UNKNOWN  # not visible
    assert "blank" not in by_name  # off-fleet, no Pkl

    cov = report["coverage"]
    assert isinstance(cov, dict)
    assert cov["repos_enumerated"] == 5
    assert cov["visibility_gap"] == 2
    assert cov["errored"] == ["broken"]
    assert cov["truncated"] == ["old-thing"]
    assert cov["repos_with_pkl"] == 2
    assert (cov["pkl_files_fetched"], cov["pkl_files_failed"]) == (4, 0)

    reconciliation = json.loads(json.dumps(report["reconciliation"]))
    recon = {r["rule"]: r for r in reconciliation}
    assert recon["K001"]["detector"] == ["old-thing"] == recon["K001"]["census"]

    # A second run is served from the cache: no new gh calls.
    calls = len(fake.calls)
    pc.run_census(tmp_path / "cache", fleet)
    repeated = fake.calls[calls:]
    # Only the errored tree is asked again (a 502 is retried by _gh).
    assert repeated and all("broken/git/trees" in " ".join(c) for c in repeated)


def test_main_writes_report_and_diff(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _fake_org(monkeypatch)
    fleet = tmp_path / "fleet.json"
    fleet.write_text(
        json.dumps(
            [{"repo": "atlanhq/atlan-one-app"}, {"repo": "atlanhq/atlan-two-app"}]
        )
    )
    baseline = tmp_path / "baseline.json"
    pc.write_baseline(
        baseline,
        "2026-11-27",
        {
            "atlan-one-app": record(pc.LEGACY, "0.35.0"),
            "atlan-two-app": record(pc.NO_PKL, None),
        },
    )
    out = tmp_path / "out"
    args = [
        "--cache-dir",
        str(tmp_path / "cache"),
        "--out-dir",
        str(out),
        "--fleet-file",
        str(fleet),
    ]
    assert pc.main([*args, "--diff-baseline", "--baseline", str(baseline)]) == 0

    report = json.loads((out / "census.json").read_text())
    assert ["atlan-one-app", "classification", "legacy -> app-pkl"] in report["diff"][
        "changed"
    ]
    assert "broken" in report["diff"]["unknown"]
    md = (out / "census.md").read_text()
    assert "Visibility gap (not scanned): 2" in md
    assert "Changes since the baseline (2026-11-27)" in md


def test_tree_scan_treats_409_as_empty(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        _gh,
        "run",
        FakeGh({"git/trees": (1, "gh: Git Repository is empty. (HTTP 409)")}),
    )
    assert pc.scan_tree(tmp_path, {"name": "r"})["status"] == "empty"


def test_blob_fetch_refuses_unsafe_paths(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(_gh, "run", FakeGh({"graphql": _graphql_blobs({SHA_APP: "x"})}))
    done, failed = pc.fetch_blobs(
        tmp_path,
        "r",
        [{"path": "../escape.pkl", "sha": SHA_APP}, {"path": "ok.pkl", "sha": SHA_APP}],
    )
    assert (done, failed) == (1, 1)
    assert not (tmp_path / "files" / "escape.pkl").exists()
    assert (tmp_path / "files" / "r" / "ok.pkl").read_text() == "x"


def test_a_failed_blob_fetch_is_counted_not_raised(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        _gh, "run", FakeGh({"graphql": (1, "gh: Bad Request (HTTP 400)")})
    )
    assert pc.fetch_blobs(tmp_path, "r", [{"path": "a.pkl", "sha": SHA_APP}]) == (0, 1)


def test_tree_scan_treats_404_as_a_wiped_default_branch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        _gh, "run", FakeGh({"git/trees": (1, "gh: Not Found (HTTP 404)")})
    )
    assert pc.scan_tree(tmp_path, {"name": "r"})["status"] == "no-default-tree"
