"""Every ``run:`` that pipes into ``tee`` must run with ``pipefail`` (FND-6157).

A step with no ``shell:`` runs ``bash -e {0}``, which has no ``pipefail``: in
``cmd | tee log`` the step's exit status is ``tee``'s, so ``cmd`` failing
leaves the step green. Only an explicit ``shell: bash`` gets GitHub's
``bash --noprofile --norc -eo pipefail {0}``.

``renovate.yaml``'s "Run Renovate" step hit exactly this: a fatal Renovate run
(auth failure, config error, crash) showed a green job, while the comment above
it claimed ``pipefail`` was on.

A step complies when its effective shell is exactly ``bash`` (set on the step,
or inherited from the job's or workflow's ``defaults.run.shell``) or when its
own ``run:`` runs ``set -o pipefail`` (or a combined flag such as
``set -euo pipefail``) as a command on a line before the first pipe into
``tee``. A mention in a comment, or a ``set`` after the pipeline, does not
count. Neither does a custom template such as ``bash {0}``: it drops
``-o pipefail``.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import cast

import pytest
from _workflows import ACTIONS, WORKFLOWS, Doc, load_workflow

#: A ``|`` (or Bash's ``|&``) that is not part of ``||``, followed by ``tee``.
_PIPE_INTO_TEE = re.compile(r"(?<!\|)\|(?!\|)&?\s*tee\b")
#: A ``set`` command, at the start of a line, whose flags turn pipefail on:
#: ``set -o pipefail``, ``set -euo pipefail``, ``set -e -o pipefail``.
_SET_PIPEFAIL = re.compile(r"^\s*set\s+(?:-\S+\s+)*-[A-Za-z]*o\s+pipefail\b")
_UNSET_PIPEFAIL = re.compile(r"^\s*set\s+(?:[-+]\S+\s+)*\+[A-Za-z]*o\s+pipefail\b")


def _pipefail_before_tee(run: str) -> bool:
    """True when ``run`` turns pipefail on before every line that pipes into tee.

    Walks the script line by line: comment lines are skipped, a ``set`` that
    enables or disables pipefail updates the state, and a pipe into tee while
    pipefail is off fails the check.
    """
    enabled = False
    for line in run.splitlines():
        if line.lstrip().startswith("#"):
            continue
        if _SET_PIPEFAIL.search(line):
            enabled = True
        elif _UNSET_PIPEFAIL.search(line):
            enabled = False
        elif _PIPE_INTO_TEE.search(line) and not enabled:
            return False
    return True


def _mapping(value: object) -> Doc:
    return cast("Doc", value) if isinstance(value, dict) else {}


def _default_shell(container: Doc) -> str | None:
    shell = _mapping(_mapping(container.get("defaults")).get("run")).get("shell")
    return shell if isinstance(shell, str) else None


def _tee_steps(path: Path) -> list[tuple[str, str | None, str]]:
    """(label, effective shell, run) for each step in ``path`` that pipes into tee."""
    doc = load_workflow(path)
    found: list[tuple[str, str | None, str]] = []

    def scan(where: str, step_list: list[Doc], inherited: str | None) -> None:
        for index, step in enumerate(step_list):
            run = step.get("run")
            if not isinstance(run, str) or not _PIPE_INTO_TEE.search(run):
                continue
            label = f"{path.relative_to(WORKFLOWS.parents[1])}: {where} step {step.get('name') or index}"
            found.append((label, step.get("shell", inherited), run))

    if "runs" in doc:  # composite action
        scan("action", _mapping(doc["runs"]).get("steps") or [], None)
        return found
    workflow_shell = _default_shell(doc)
    for job_id, raw_job in _mapping(doc.get("jobs")).items():
        job = _mapping(raw_job)
        scan(
            f"job {job_id}",
            job.get("steps") or [],
            _default_shell(job) or workflow_shell,
        )
    return found


def _yaml_files() -> list[Path]:
    files = [*WORKFLOWS.glob("*.y*ml"), *ACTIONS.glob("*/action.y*ml")]
    return sorted(p for p in files if p.suffix in {".yaml", ".yml"})


def test_scan_covers_files() -> None:
    files = _yaml_files()
    assert any(p.parent == WORKFLOWS for p in files), "no workflows found"
    assert any(p.parent.parent == ACTIONS for p in files), "no composite actions found"


def test_renovate_step_is_in_scope() -> None:
    # The scan must see the step this guard was written for; if it stops
    # piping into tee this test should be revisited, not silently pass.
    labels = [label for label, _, _ in _tee_steps(WORKFLOWS / "renovate.yaml")]
    assert any("Run Renovate" in label for label in labels), labels


@pytest.mark.parametrize(
    "path",
    _yaml_files(),
    ids=lambda p: p.name if p.parent == WORKFLOWS else p.parent.name,
)
def test_pipe_into_tee_runs_with_pipefail(path: Path) -> None:
    offenders = [
        f"{label} (shell: {shell or 'unset -> bash -e, no pipefail'})"
        for label, shell, run in _tee_steps(path)
        if shell != "bash" and not _pipefail_before_tee(run)
    ]
    assert not offenders, (
        "these steps pipe into tee without pipefail, so the piped command's "
        "failure is swallowed; add `shell: bash` or `set -o pipefail`:\n"
        + "\n".join(offenders)
    )


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["bash", "-e", "-c", "false | tee /dev/null"], 0),
        (
            [
                "bash",
                "--noprofile",
                "--norc",
                "-eo",
                "pipefail",
                "-c",
                "false | tee /dev/null",
            ],
            1,
        ),
    ],
    ids=["default-shell-swallows", "shell-bash-fails"],
)
def test_shell_semantics_premise(argv: list[str], expected: int) -> None:
    # The premise of the guard: GitHub's unspecified shell (`bash -e {0}`)
    # swallows a failure before `| tee`; `shell: bash` does not.
    assert subprocess.run(argv, check=False).returncode == expected


@pytest.mark.parametrize(
    ("text", "matches"),
    [
        ("cmd 2>&1 | tee log", True),
        ("cmd |tee -a log", True),
        ("cmd || tee log", False),
        ("cmd | teepee", False),
        ("cmd |& tee log", True),
        ("cmd ||& tee log", False),
    ],
)
def test_pipe_pattern(text: str, matches: bool) -> None:
    assert bool(_PIPE_INTO_TEE.search(text)) is matches


@pytest.mark.parametrize(
    ("run", "protected"),
    [
        ("set -o pipefail\ncmd | tee log", True),
        ("set -euo pipefail\ncmd | tee log", True),
        ("  set -e -o pipefail\ncmd |& tee log", True),
        ("cmd | tee log", False),
        ("# pipefail\ncmd | tee log", False),
        ("# set -o pipefail\ncmd | tee log", False),
        ("cmd | tee log\nset -o pipefail", False),
        ("set -o pipefail\nset +o pipefail\ncmd | tee log", False),
        ("echo pipefail | tee log", False),
    ],
)
def test_pipefail_must_be_set_before_the_pipe(run: str, protected: bool) -> None:
    assert _pipefail_before_tee(run) is protected
