"""No workflow or composite action pipes a download into a shell (FND-6158).

``curl … | sh`` runs whatever the server returns, unverified, with the job's
token and secrets in reach. The org security baseline bans it, and an unpinned
install script also moves every caller to the tool's latest release with no
SDK change: connector-integration-tests used to install the Temporal CLI that
way, so a breaking CLI release could turn the integration tier red fleet-wide.

The first test scans every file under ``.github/actions`` and
``.github/workflows``. The second pins what replaced the Temporal install: a
release tarball at one named version, checked against its SHA-256.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from _workflows import ACTIONS, WORKFLOWS, load_workflow, step_named

_SHELL = r"(?:ba|da|k|z)?sh"
_FETCH = r"(?:curl|wget)"

#: Prefixes that still run the command after them: ``sudo -E``, ``env A=1``,
#: and the ``command`` / ``exec`` / ``nohup`` wrappers, in any order.
_WRAPPER = r"(?:(?:sudo(?:\s+-\S+)*|env(?:\s+\S+=\S*)*|command|exec|nohup)\s+)*"

#: Forms that execute fetched content: a pipe into a shell (optionally through
#: a wrapper), ``sh -c "$(curl …)"`` and ``bash <(curl …)``.
_PIPE_TO_SHELL = re.compile(
    rf"\b{_FETCH}\b[^\n|]*\|\s*{_WRAPPER}{_SHELL}\b"
    rf"|\b{_SHELL}\s+(?:-\w+\s+)*[\"']?\$\(\s*{_FETCH}\b"
    rf"|\b{_SHELL}\s+<\(\s*{_FETCH}\b"
)

INTEGRATION_ACTION = ACTIONS / "connector-integration-tests" / "action.yaml"


def _logical_lines(text: str) -> list[str]:
    """Lines with shell ``\\`` continuations joined, so a split pipe is one line."""
    return re.sub(r"\\\n\s*", " ", text).splitlines()


def _offenders(root: Path) -> list[str]:
    found: list[str] = []
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        text = path.read_text(encoding="utf-8", errors="replace")
        for line in _logical_lines(text):
            if _PIPE_TO_SHELL.search(line):
                found.append(f"{path.relative_to(root.parent.parent)}: {line.strip()}")
    return found


@pytest.mark.parametrize(
    "line",
    [
        "curl -sSf https://example.invalid/install.sh | sh",
        'with-retry.sh bash -c "curl -sSf https://example.invalid/cli.sh | sh"',
        "wget -qO- https://example.invalid/i.sh | bash",
        "curl -fsSL https://example.invalid/i.sh | sudo -E bash -s -- --flag",
        "curl -fsSL https://example.invalid/i.sh | env FOO=1 zsh",
        "curl -fsSL https://example.invalid/i.sh | command bash",
        "curl -fsSL https://example.invalid/i.sh | sudo env A=1 command sh",
        'sh -c "$(curl -fsSL https://example.invalid/i.sh)"',
        "bash <(curl -s https://example.invalid/i.sh)",
    ],
)
def test_pattern_flags_pipe_to_shell(line: str) -> None:
    assert _PIPE_TO_SHELL.search(line), line


@pytest.mark.parametrize(
    "line",
    [
        "curl -sf http://localhost:3500/v1.0/metadata >/dev/null 2>&1 && break",
        'wget -q "https://example.invalid/x.tar.gz" -O /tmp/x.tar.gz',
        "curl -s https://example.invalid/api | jq .name",
        'echo "abc  /tmp/x" | sha256sum -c -',
        "curl -sL https://example.invalid/x | shasum -a 256",
    ],
)
def test_pattern_ignores_plain_downloads(line: str) -> None:
    assert not _PIPE_TO_SHELL.search(line), line


def test_backslash_continuation_is_joined() -> None:
    text = "curl -sSf \\\n    https://example.invalid/i.sh \\\n  | sh\n"
    assert any(_PIPE_TO_SHELL.search(line) for line in _logical_lines(text))


@pytest.mark.parametrize("root", [ACTIONS, WORKFLOWS], ids=lambda p: p.name)
def test_no_download_is_piped_into_a_shell(root: Path) -> None:
    offenders = _offenders(root)
    assert not offenders, (
        "Download a pinned artifact and verify its checksum instead of piping "
        "a fetched script into a shell:\n  " + "\n  ".join(offenders)
    )


def test_temporal_cli_is_a_pinned_checksummed_release() -> None:
    step = step_named(load_workflow(INTEGRATION_ACTION), "Install Temporal CLI")
    env: dict[str, object] = step.get("env") or {}
    version = str(env.get("TEMPORAL_CLI_VERSION", ""))
    sha = str(env.get("TEMPORAL_CLI_SHA256", ""))
    assert re.fullmatch(r"\d+\.\d+\.\d+", version), (
        f"TEMPORAL_CLI_VERSION must be an exact release, got {version!r}"
    )
    assert re.fullmatch(r"[0-9a-f]{64}", sha), (
        f"TEMPORAL_CLI_SHA256 must be a SHA-256 hex digest, got {sha!r}"
    )
    run = str(step.get("run", ""))
    assert (
        "https://github.com/temporalio/cli/releases/download/v${TEMPORAL_CLI_VERSION}/"
        in run
    ), "the CLI must come from a temporalio/cli release at the pinned version"
    # The file checked must be the file downloaded and the file extracted, and
    # the check must come before the extract: a checksum over any other path
    # leaves the tarball unverified.
    tarball = '"/tmp/${TARBALL}"'
    download = run.find(f"-O {tarball}")
    check = run.find('"${TEMPORAL_CLI_SHA256}  /tmp/${TARBALL}" | sha256sum -c -')
    extract = run.find(f"tar -xzf {tarball}")
    assert -1 not in (download, check, extract), (
        "download to, sha256sum-check and extract the same /tmp/${TARBALL}"
    )
    assert download < check < extract, (
        "the tarball must be checked against TEMPORAL_CLI_SHA256 after the "
        "download and before it is extracted"
    )


def test_temporal_cli_version_has_one_source() -> None:
    """Only the install step's env names the version, so a bump is one edit."""
    step = step_named(load_workflow(INTEGRATION_ACTION), "Install Temporal CLI")
    env: dict[str, object] = step.get("env") or {}
    version = str(env.get("TEMPORAL_CLI_VERSION", ""))
    assert version
    mentions = [
        str(path)
        for root in (ACTIONS, WORKFLOWS)
        for path in root.rglob("*")
        if path.is_file()
        and re.search(
            rf"temporal_cli_{re.escape(version)}_|temporalio/cli/releases/download/v{re.escape(version)}",
            path.read_text(encoding="utf-8", errors="replace"),
        )
    ]
    assert not mentions, (
        "Temporal CLI version hardcoded outside TEMPORAL_CLI_VERSION: "
        + ", ".join(mentions)
    )
    text = INTEGRATION_ACTION.read_text(encoding="utf-8")
    assert text.count(f'TEMPORAL_CLI_VERSION: "{version}"') == 1
