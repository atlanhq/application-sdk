"""Tests for .github/scripts/attest_image.py.

What must hold: attestations go to the digest customers pull (never a tag), one
SBOM per real platform (buildx's attestation entries are not platforms), and
provenance describes the run that BUILT the image, read from its labels, even
when a release promotes a candidate another run built. ``crane``, ``trivy``
and ``cosign`` are stubbed at ``run``; everything else runs for real.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import attest_image as ai
import pytest

_REPO = "docker.io/atlanhq/atlan-example-app"
_IMAGE = f"{_REPO}@sha256:index"
_BASE = (
    "registry.atlan.com/public/app-runtime-base:3="
    "docker-image://ghcr.io/atlanhq/app-runtime-base@sha256:abc123"
)


def _labels(**overrides: str) -> dict[str, str]:
    """Labels a bump-PR candidate build stamped (not the release run's values)."""
    labels = {
        ai.SOURCE_LABEL: "https://github.com/atlanhq/atlan-example-app",
        ai.REVISION_LABEL: "candidatesha",
        f"{ai.BUILD_LABEL}repository-id": "1",
        f"{ai.BUILD_LABEL}repository-owner-id": "2",
        f"{ai.BUILD_LABEL}ref": "refs/pull/7/merge",
        f"{ai.BUILD_LABEL}workflow-ref": (
            "atlanhq/atlan-example-app/.github/workflows/build-and-publish.yaml"
            "@refs/pull/7/merge"
        ),
        f"{ai.BUILD_LABEL}event-name": "pull_request",
        f"{ai.BUILD_LABEL}runner-environment": "github-hosted",
        f"{ai.BUILD_LABEL}run-id": "111",
        f"{ai.BUILD_LABEL}run-attempt": "2",
        f"{ai.BUILD_LABEL}base-build-contexts": _BASE,
    }
    labels.update(overrides)
    return {k: v for k, v in labels.items() if v != "<drop>"}


def _config(labels: dict[str, str] | None) -> str:
    return json.dumps({"config": {"Labels": labels}})


def _index() -> str:
    return json.dumps(
        {
            "manifests": [
                {
                    "digest": "sha256:amd",
                    "platform": {"os": "linux", "architecture": "amd64"},
                },
                {
                    "digest": "sha256:arm",
                    "platform": {
                        "os": "linux",
                        "architecture": "arm64",
                        "variant": "v8",
                    },
                },
                {
                    "digest": "sha256:att",
                    "platform": {"os": "unknown", "architecture": "unknown"},
                },
            ]
        }
    )


class _Recorder:
    def __init__(
        self,
        manifest: str,
        config: str | None = None,
        fail_on: str = "",
    ) -> None:
        self.manifest = manifest
        self.config = _config(_labels()) if config is None else config
        self.fail_on = fail_on
        self.calls: list[list[str]] = []

    def __call__(self, cmd: list[str]) -> str:
        self.calls.append(cmd)
        if self.fail_on and cmd[0] == self.fail_on:
            raise ai.AttestError(f"{cmd[0]} failed")
        if cmd[:2] == ["crane", "manifest"]:
            return self.manifest
        if cmd[:2] == ["crane", "config"]:
            return self.config
        if cmd[:2] == ["trivy", "image"]:
            Path(cmd[cmd.index("--output") + 1]).write_text("{}")
        return ""

    def of(self, tool: str) -> list[list[str]]:
        return [c for c in self.calls if c[0] == tool]


@pytest.fixture
def stub(monkeypatch: pytest.MonkeyPatch) -> _Recorder:
    rec = _Recorder(_index())
    monkeypatch.setattr(ai, "run", rec)
    return rec


def _attested_predicate(rec: _Recorder) -> dict[str, object]:
    prov = next(c for c in rec.of("cosign") if "slsaprovenance1" in c)
    return json.loads(Path(prov[prov.index("--predicate") + 1]).read_text())


def test_one_sbom_per_platform_skipping_attestation_entries(
    stub: _Recorder, tmp_path: Path
) -> None:
    ai.attest(_IMAGE, tmp_path)

    scanned = [c[-1] for c in stub.of("trivy")]
    assert scanned == [f"{_REPO}@sha256:amd", f"{_REPO}@sha256:arm"]
    assert all("--image-src" in c and "remote" in c for c in stub.of("trivy"))


def test_every_attestation_targets_the_index_digest(
    stub: _Recorder, tmp_path: Path
) -> None:
    ai.attest(_IMAGE, tmp_path)

    cosign = stub.of("cosign")
    assert [c[c.index("--type") + 1] for c in cosign] == [
        "cyclonedx",
        "cyclonedx",
        "slsaprovenance1",
    ]
    assert all(c[-1] == _IMAGE and "--yes" in c for c in cosign)


def test_a_promoted_candidate_gets_the_candidate_runs_provenance(
    stub: _Recorder, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The release run's own context: none of it may reach the provenance.
    for name, value in {
        "GITHUB_RUN_ID": "999",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_SHA": "releasesha",
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_EVENT_NAME": "push",
    }.items():
        monkeypatch.setenv(name, value)

    ai.attest(_IMAGE, tmp_path)

    assert stub.of("crane")[-1] == ["crane", "config", f"{_REPO}@sha256:amd"]
    pred = _attested_predicate(stub)
    text = json.dumps(pred)
    assert "999" not in text and "releasesha" not in text
    build = pred["buildDefinition"]
    assert isinstance(build, dict)
    assert build["resolvedDependencies"][0] == {
        "uri": "git+https://github.com/atlanhq/atlan-example-app@refs/pull/7/merge",
        "digest": {"gitCommit": "candidatesha"},
    }
    assert build["internalParameters"]["github"]["event_name"] == "pull_request"
    run = pred["runDetails"]
    assert isinstance(run, dict)
    assert run["metadata"]["invocationId"] == (
        "https://github.com/atlanhq/atlan-example-app/actions/runs/111/attempts/2"
    )


def test_provenance_records_the_labelled_base_digest(
    stub: _Recorder, tmp_path: Path
) -> None:
    ai.attest(_IMAGE, tmp_path)

    deps = _attested_predicate(stub)["buildDefinition"]
    assert isinstance(deps, dict)
    assert deps["resolvedDependencies"][1] == {
        "uri": "pkg:docker/ghcr.io/atlanhq/app-runtime-base",
        "digest": {"sha256": "abc123"},
    }


def test_provenance_omits_the_base_when_the_redirect_did_not_fire() -> None:
    ctx, missing = ai.context_from_labels(
        _config(_labels(**{f"{ai.BUILD_LABEL}base-build-contexts": ""}))
    )
    assert ctx is not None and missing == []
    deps = ai.provenance_predicate(ctx)["buildDefinition"]["resolvedDependencies"]
    assert len(deps) == 1


def test_provenance_names_workflow_and_builder() -> None:
    ctx, _ = ai.context_from_labels(_config(_labels()))
    assert ctx is not None
    pred = ai.provenance_predicate(ctx)

    build = pred["buildDefinition"]
    assert build["buildType"] == ai.BUILD_TYPE
    assert build["externalParameters"]["workflow"] == {
        "ref": "refs/pull/7/merge",
        "repository": "https://github.com/atlanhq/atlan-example-app",
        "path": ".github/workflows/build-and-publish.yaml",
    }
    assert pred["runDetails"]["builder"]["id"] == ai.BUILDER_ID


@pytest.mark.parametrize(
    "config",
    [
        _config(None),
        _config(
            {
                ai.SOURCE_LABEL: "https://github.com/atlanhq/atlan-example-app",
                ai.REVISION_LABEL: "oldsha",
            }
        ),
        _config(_labels(**{f"{ai.BUILD_LABEL}run-id": "<drop>"})),
        _config(_labels(**{ai.REVISION_LABEL: ""})),
    ],
    ids=["no-labels", "oci-labels-only", "one-build-label-missing", "empty-commit"],
)
def test_an_image_without_build_labels_gets_sboms_but_no_provenance(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    config: str,
) -> None:
    rec = _Recorder(_index(), config=config)
    monkeypatch.setattr(ai, "run", rec)

    lines = ai.attest(_IMAGE, tmp_path)

    kinds = [c[c.index("--type") + 1] for c in rec.of("cosign")]
    assert kinds == ["cyclonedx", "cyclonedx"]
    assert "::warning::" in capsys.readouterr().out
    assert "skipped" in lines[-1]


def test_a_source_label_that_is_not_a_repo_url_skips_provenance() -> None:
    ctx, missing = ai.context_from_labels(
        _config(_labels(**{ai.SOURCE_LABEL: "not-a-url"}))
    )
    assert ctx is None and "not a repository URL" in missing[0]


def test_single_platform_image_gets_one_sbom_of_itself(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rec = _Recorder(json.dumps({"config": {}, "layers": []}))
    monkeypatch.setattr(ai, "run", rec)

    ai.attest(_IMAGE, tmp_path)

    assert [c[-1] for c in rec.of("trivy")] == [_IMAGE]
    assert rec.of("crane")[-1] == ["crane", "config", _IMAGE]


def test_a_tag_is_refused(stub: _Recorder, tmp_path: Path) -> None:
    with pytest.raises(ai.AttestError, match="not a digest reference"):
        ai.attest(f"{_REPO}:latest", tmp_path)
    assert stub.calls == []


def test_an_index_with_no_platforms_is_an_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(ai, "run", _Recorder(json.dumps({"manifests": []})))

    with pytest.raises(ai.AttestError, match="no platform manifests"):
        ai.attest(_IMAGE, tmp_path)


def test_provenance_without_a_commit_is_refused() -> None:
    ctx, _ = ai.context_from_labels(_config(_labels()))
    assert ctx is not None
    with pytest.raises(ai.AttestError, match="commit SHA"):
        ai.provenance_predicate(ai.BuildContext(**{**ctx.__dict__, "commit_sha": ""}))


def test_a_tool_failure_fails_the_run(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(ai, "run", _Recorder(_index(), fail_on="cosign"))

    assert ai.main(["--image", _IMAGE, "--workdir", str(tmp_path)]) == 1
    assert "::error::cosign failed" in capsys.readouterr().err


def test_run_turns_a_nonzero_exit_into_an_attest_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_run(cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 3, stdout="", stderr="denied\n")

    monkeypatch.setattr(ai.subprocess, "run", fake_run)

    with pytest.raises(
        ai.AttestError, match=r"`crane manifest` failed \(exit 3\): denied"
    ):
        ai.run(["crane", "manifest", _IMAGE])


def test_run_bounds_the_command_and_reports_a_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_run(cmd: list[str], *, timeout: float, **_: object) -> None:
        raise subprocess.TimeoutExpired(cmd, timeout)

    monkeypatch.setattr(ai.subprocess, "run", fake_run)

    with pytest.raises(
        ai.AttestError, match=f"`cosign attest` timed out after {ai.COMMAND_TIMEOUT_S}s"
    ):
        ai.run(["cosign", "attest", _IMAGE])
