"""Tests for .github/scripts/attest_image.py.

What must hold: attestations go to the digest customers pull (never a tag), one
SBOM per real platform (buildx's attestation entries are not platforms), and
provenance names the exact source commit. ``crane``, ``trivy`` and ``cosign``
are stubbed at ``run``; everything else runs for real.
"""

from __future__ import annotations

import json
from pathlib import Path

import attest_image as ai
import pytest

_REPO = "docker.io/atlanhq/atlan-example-app"
_IMAGE = f"{_REPO}@sha256:index"
_BASE = (
    "registry.atlan.com/public/app-runtime-base:3="
    "docker-image://ghcr.io/atlanhq/app-runtime-base@sha256:abc123"
)


def _ctx(**overrides: str) -> ai.BuildContext:
    fields = {
        "server_url": "https://github.com",
        "repository": "atlanhq/atlan-example-app",
        "repository_id": "1",
        "repository_owner_id": "2",
        "ref": "refs/heads/main",
        "commit_sha": "deadbeef",
        "workflow_ref": (
            "atlanhq/atlan-example-app/.github/workflows/build-and-publish.yaml"
            "@refs/heads/main"
        ),
        "event_name": "push",
        "runner_environment": "github-hosted",
        "run_id": "42",
        "run_attempt": "1",
        "base_build_contexts": _BASE,
    }
    fields.update(overrides)
    return ai.BuildContext(**fields)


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
    def __init__(self, manifest: str, fail_on: str = "") -> None:
        self.manifest = manifest
        self.fail_on = fail_on
        self.calls: list[list[str]] = []

    def __call__(self, cmd: list[str]) -> str:
        self.calls.append(cmd)
        if self.fail_on and cmd[0] == self.fail_on:
            raise ai.AttestError(f"{cmd[0]} failed")
        if cmd[:2] == ["crane", "manifest"]:
            return self.manifest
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


def test_one_sbom_per_platform_skipping_attestation_entries(
    stub: _Recorder, tmp_path: Path
) -> None:
    ai.attest(_IMAGE, _ctx(), tmp_path)

    scanned = [c[-1] for c in stub.of("trivy")]
    assert scanned == [f"{_REPO}@sha256:amd", f"{_REPO}@sha256:arm"]
    assert all("--image-src" in c and "remote" in c for c in stub.of("trivy"))


def test_every_attestation_targets_the_index_digest(
    stub: _Recorder, tmp_path: Path
) -> None:
    ai.attest(_IMAGE, _ctx(), tmp_path)

    cosign = stub.of("cosign")
    assert [c[c.index("--type") + 1] for c in cosign] == [
        "cyclonedx",
        "cyclonedx",
        "slsaprovenance1",
    ]
    assert all(c[-1] == _IMAGE and "--yes" in c for c in cosign)


def test_single_platform_image_gets_one_sbom_of_itself(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rec = _Recorder(json.dumps({"config": {}, "layers": []}))
    monkeypatch.setattr(ai, "run", rec)

    ai.attest(_IMAGE, _ctx(), tmp_path)

    assert [c[-1] for c in rec.of("trivy")] == [_IMAGE]


def test_a_tag_is_refused(stub: _Recorder, tmp_path: Path) -> None:
    with pytest.raises(ai.AttestError, match="not a digest reference"):
        ai.attest(f"{_REPO}:latest", _ctx(), tmp_path)
    assert stub.calls == []


def test_an_index_with_no_platforms_is_an_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rec = _Recorder(json.dumps({"manifests": []}))
    monkeypatch.setattr(ai, "run", rec)

    with pytest.raises(ai.AttestError, match="no platform manifests"):
        ai.attest(_IMAGE, _ctx(), tmp_path)


def test_provenance_names_source_commit_workflow_run_and_base() -> None:
    pred = ai.provenance_predicate(_ctx())

    build = pred["buildDefinition"]
    assert build["buildType"] == ai.BUILD_TYPE
    assert build["externalParameters"]["workflow"] == {
        "ref": "refs/heads/main",
        "repository": "https://github.com/atlanhq/atlan-example-app",
        "path": ".github/workflows/build-and-publish.yaml",
    }
    assert build["resolvedDependencies"] == [
        {
            "uri": "git+https://github.com/atlanhq/atlan-example-app@refs/heads/main",
            "digest": {"gitCommit": "deadbeef"},
        },
        {
            "uri": "pkg:docker/ghcr.io/atlanhq/app-runtime-base",
            "digest": {"sha256": "abc123"},
        },
    ]
    run = pred["runDetails"]
    assert run["builder"]["id"] == ai.BUILDER_ID
    assert run["metadata"]["invocationId"].endswith("/actions/runs/42/attempts/1")


def test_provenance_omits_the_base_when_the_redirect_did_not_fire() -> None:
    deps = ai.provenance_predicate(_ctx(base_build_contexts=""))["buildDefinition"][
        "resolvedDependencies"
    ]
    assert len(deps) == 1


def test_provenance_without_a_commit_is_refused() -> None:
    with pytest.raises(ai.AttestError, match="commit SHA"):
        ai.provenance_predicate(_ctx(commit_sha=""))


def test_the_provenance_file_attested_is_the_predicate(
    stub: _Recorder, tmp_path: Path
) -> None:
    ai.attest(_IMAGE, _ctx(), tmp_path)

    prov = next(c for c in stub.of("cosign") if "slsaprovenance1" in c)
    written = json.loads(Path(prov[prov.index("--predicate") + 1]).read_text())
    assert written == ai.provenance_predicate(_ctx())


def test_a_tool_failure_fails_the_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(ai, "run", _Recorder(_index(), fail_on="cosign"))
    argv = ["--image", _IMAGE, "--workdir", str(tmp_path)]
    for name, value in {
        "server-url": "https://github.com",
        "repository": "atlanhq/atlan-example-app",
        "repository-id": "1",
        "repository-owner-id": "2",
        "ref": "refs/heads/main",
        "commit-sha": "deadbeef",
        "workflow-ref": "atlanhq/atlan-example-app/.github/workflows/b.yaml@refs/heads/main",
        "event-name": "push",
        "runner-environment": "github-hosted",
        "run-id": "42",
        "run-attempt": "1",
    }.items():
        argv += [f"--{name}", value]

    assert ai.main(argv) == 1
    assert "::error::cosign failed" in capsys.readouterr().err
