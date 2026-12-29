"""Tests for K036 (non-standard generate task) and K037 (generation opt-outs)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from conformance.suite.checks import generate_task, release_contract
from conformance.suite.checks._ast_common._poe import (
    ShellCommand,
    poe_task_line,
    shell_commands,
)
from conformance.suite.rules import get_rule
from conformance.suite.schema.disposition import EnforcementTier, RuleScope
from conformance.suite.schema.findings import Finding

_REPO_ROOT = Path(__file__).resolve().parents[3]

_PKL = 'PKL="$(python -m application_sdk.dev.pkl path)"'
_EVAL = '"$PKL" eval --project-dir contract -m . contract/app.pkl'
_CHECK = "uvx ruff==0.17.8 check --fix --quiet --force-exclude app/generated"
_FORMAT = "uvx ruff==0.17.8 format --force-exclude app/generated"
_STANDARD = ("set -e", _PKL, _EVAL, _CHECK, _FORMAT)
_PLAYGROUND = (
    "npm exec --yes -- @atlanhq/app-playground@3 "
    "install-to app/generated/frontend/static"
)
_HEADER = '[project]\nname = "demo"\n\n[tool.poe.tasks]\n'


def _shell_task(*commands: str) -> str:
    body = "\n".join(f"  {c}" for c in commands)
    return f"{_HEADER}generate.shell = '''\n{body}\n'''\n"


def _scan(tmp_path: Path, files: dict[str, str]) -> list[Finding]:
    files = {
        "contract/app.pkl": 'amends "@app-contract-toolkit/App.pkl"\n',
        **files,
    }
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return generate_task.scan_all(generate_task.discover(tmp_path), tmp_path)


def _k036(tmp_path: Path, pyproject: str) -> list[Finding]:
    return [
        f for f in _scan(tmp_path, {"pyproject.toml": pyproject}) if f.rule_id == "K036"
    ]


# ---------------------------------------------------------------------------
# K036 — accepted
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "pyproject",
    [
        _shell_task(*_STANDARD),
        _shell_task(*_STANDARD, _PLAYGROUND),
        _shell_task(
            *_STANDARD,
            "npx -y @atlanhq/app-playground install-to app/generated/frontend/static",
        ),
        _shell_task(*(c.replace("0.17.8", "0.19.1") for c in _STANDARD)),
        _shell_task(*(c.replace(" --quiet", "") for c in _STANDARD)),
        _shell_task(*_STANDARD[:-1], _FORMAT + " -q"),
        _shell_task("set -euo pipefail", *_STANDARD[1:]),
        _shell_task(
            "# Regenerate everything.",
            "set -e; " + _PKL,
            "'${PKL}' eval \\".replace("'", '"'),
            "  contract/app.pkl --multiple-file-output-path=. \\",
            "  --project-dir=contract   # one root",
            _CHECK + "/",
            _FORMAT,
        ),
        _shell_task(*(c.replace("PKL", "pkl_bin") for c in _STANDARD)),
        _shell_task(*_STANDARD[:3], "sh contract/post-generate.sh", *_STANDARD[3:]),
        _HEADER
        + 'generate = { help = "Regenerate.", interpreter = "bash", shell = """\n'
        + "\n".join(_STANDARD).replace("\\", "\\\\")
        + '\n""" }\n',
        "[tool.poe.tasks.generate]\nhelp = 'x'\nshell = '''\n"
        + "\n".join(_STANDARD)
        + "\n'''\n",
        "[tool.poe]\ndefault_task_type = 'shell'\n[tool.poe.tasks]\ngenerate = '''\n"
        + "\n".join(_STANDARD)
        + "\n'''\n",
    ],
    ids=[
        "documented",
        "playground",
        "playground-npx",
        "another-ruff-version",
        "not-quiet",
        "quieter",
        "stricter-set",
        "same-commands-other-layout",
        "another-variable-name",
        "hook-is-reported-elsewhere",
        "inline-table",
        "own-table",
        "default-task-type-shell",
    ],
)
def test_k036_standard_task_passes(tmp_path: Path, pyproject: str) -> None:
    assert _k036(tmp_path, pyproject) == []


@pytest.mark.parametrize(
    "rel",
    [
        "docs/guides/pkl-contracts.md",
        "contract-toolkit/README.md",
        ".claude/skills/make-contract/SKILL.md",
    ],
)
def test_k036_accepts_the_task_the_docs_show(tmp_path: Path, rel: str) -> None:
    """The task an author copies from the docs must be the one the rule wants."""
    text = (_REPO_ROOT / rel).read_text(encoding="utf-8")
    tasks = re.findall(r'^generate\.shell = """\n.*?^"""', text, re.S | re.M)
    assert tasks, f"{rel} shows no generate task"
    for task in tasks:
        assert _k036(tmp_path, f"[tool.poe.tasks]\n{task}\n") == []


# ---------------------------------------------------------------------------
# K036 — reported
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("pyproject", "expected"),
    [
        (_shell_task(*_STANDARD[1:]), "does not run `set -e`"),
        (
            _shell_task("set -e", "PKL=pkl", *_STANDARD[2:]),
            "does not run `PKL=",
        ),
        (
            _shell_task("set -e", _EVAL.replace('"$PKL"', "pkl"), _CHECK, _FORMAT),
            "also runs `pkl eval --project-dir contract -m . contract/app.pkl`",
        ),
        (
            _shell_task(*_STANDARD[:3], _EVAL, *_STANDARD[3:]),
            'repeats `"$PKL" eval',
        ),
        (
            _shell_task(
                *_STANDARD[:3], '"$PKL" eval -m . contract/creds.pkl', *_STANDARD[3:]
            ),
            'also runs `"$PKL" eval -m . contract/creds.pkl`',
        ),
        (
            _shell_task(
                "set -e", _PKL, _EVAL.replace("-m .", "-m build"), _CHECK, _FORMAT
            ),
            'also runs `"$PKL" eval --project-dir contract -m build',
        ),
        (
            _shell_task(*(c.replace("ruff==0.17.8", "ruff") for c in _STANDARD)),
            "also runs `uvx ruff check",
        ),
        (
            _shell_task(*(c.replace("==0.17.8", "@latest") for c in _STANDARD)),
            "also runs `uvx ruff@latest check",
        ),
        (
            _shell_task(
                *(c.replace("app/generated", "app/generated/*.py") for c in _STANDARD)
            ),
            "also runs `uvx ruff==0.17.8 check",
        ),
        (
            _shell_task(*(c.replace("--force-exclude ", "") for c in _STANDARD)),
            "does not run `uvx ruff==<version> check",
        ),
        (
            _shell_task(
                *(c.replace("--fix", "--fix --select F401") for c in _STANDARD)
            ),
            "--select F401",
        ),
        (_shell_task(*_STANDARD[:3]), "does not run `uvx ruff==<version> check"),
        (
            _shell_task("set -e", "rm -rf app/generated", *_STANDARD[1:]),
            "also runs `rm -rf app/generated`",
        ),
        (
            _shell_task(*_STANDARD, "cp app/generated/_input.py app/inputs.py"),
            "also runs `cp app/generated/_input.py app/inputs.py`",
        ),
        (
            _shell_task(*_STANDARD, _PLAYGROUND.replace("frontend/static", "../ui")),
            "also runs `npm exec",
        ),
        (
            _shell_task("set -e", _PKL, _EVAL, _FORMAT, _CHECK),
            "out of order",
        ),
        (
            _shell_task("set -e", _PKL, f"{_EVAL} && {_CHECK} && {_FORMAT}"),
            "joins commands with `&&`",
        ),
        (
            _shell_task("set -e", _PKL, _EVAL, _CHECK + " || true", _FORMAT),
            "joins commands with `||`",
        ),
        (
            _HEADER
            + 'generate = "pkl eval --project-dir contract -m . contract/app.pkl"\n',
            "not a `shell` task",
        ),
        (_HEADER + 'generate = "make generate"\n', "not a `shell` task"),
        (_HEADER + 'generate.sequence = ["_eval", "_format"]\n', "not a `shell` task"),
        (
            _shell_task(*_STANDARD) + "generate.ignore_fail = true\n",
            "sets `ignore_fail`",
        ),
        (
            _shell_task(*_STANDARD) + 'generate.interpreter = "python"\n',
            "runs under the `python` interpreter",
        ),
    ],
)
def test_k036_other_tasks_fire(tmp_path: Path, pyproject: str, expected: str) -> None:
    findings = _k036(tmp_path, pyproject)
    assert len(findings) == 1
    assert expected in findings[0].message
    assert findings[0].file == "pyproject.toml"
    assert not findings[0].suppressed


@pytest.mark.parametrize(
    "tasks",
    ["", "[tool.poe.tasks]\nstart = 'x'\n", "[tool.poe.tasks]\ngenerate = ''\n"],
    ids=["no-tasks", "other-tasks", "empty-task"],
)
def test_missing_task_is_k012_alone(tmp_path: Path, tasks: str) -> None:
    assert _k036(tmp_path, tasks) == []
    k012 = release_contract.scan_all(release_contract.discover(tmp_path), tmp_path)
    assert [f.rule_id for f in k012] == ["K012"]


def test_non_standard_task_is_k036_alone(tmp_path: Path) -> None:
    assert len(_k036(tmp_path, _HEADER + 'generate = "make generate"\n')) == 1
    assert (
        release_contract.scan_all(release_contract.discover(tmp_path), tmp_path) == []
    )


def test_k036_skips_a_repo_without_an_app_contract(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(_HEADER + 'generate = "x"\n')
    (tmp_path / "contract").mkdir()
    assert generate_task.discover(tmp_path) == []
    assert generate_task.scan_all([], tmp_path) == []


def test_k036_malformed_pyproject_is_not_its_concern(tmp_path: Path) -> None:
    assert _k036(tmp_path, "[tool.poe.tasks\n") == []


def test_k036_anchors_and_suppresses_on_the_task_line(tmp_path: Path) -> None:
    pyproject = (
        _HEADER
        + "start = 'x'\n"
        + "# conformance: ignore[K036] the toolkit change is tracked\n"
        + 'generate = "make generate"\n'
    )
    (finding,) = _k036(tmp_path, pyproject)
    assert pyproject.splitlines()[finding.line - 1] == 'generate = "make generate"'
    assert finding.suppressed


def test_k036_long_extra_commands_are_cut(tmp_path: Path) -> None:
    extras = [f"echo {'x' * 80}{i}" for i in range(5)]
    (finding,) = _k036(tmp_path, _shell_task(*_STANDARD, *extras))
    assert "and 2 more" in finding.message
    assert "x" * 60 not in finding.message


# ---------------------------------------------------------------------------
# K037
# ---------------------------------------------------------------------------

_WORKFLOW = """\
jobs:
  other:
    uses: ./.github/workflows/local.yaml
    with:
      check-freshness: false
  freshness:
    uses: atlanhq/application-sdk/.github/workflows/generated-freshness.yaml@main
    # with:
    #   check-freshness: false
"""


def _k037(tmp_path: Path, files: dict[str, str]) -> list[Finding]:
    return [f for f in _scan(tmp_path, files) if f.rule_id == "K037"]


@pytest.mark.parametrize(
    "field", ["emitAtlanYaml", "emitAppYaml", "emitGeneratedArtifacts"]
)
@pytest.mark.parametrize("rel", ["contract/app.pkl", "contract/entrypoints/miner.pkl"])
def test_k037_emit_false_fires(tmp_path: Path, field: str, rel: str) -> None:
    (finding,) = _k037(tmp_path, {rel: f'name = "demo"\n{field} = false\n'})
    assert (finding.file, finding.line) == (rel, 2)
    assert finding.discriminator == field
    assert field in finding.message


@pytest.mark.parametrize(
    "text",
    [
        "emitAtlanYaml = true\n",
        "// emitAtlanYaml = false\n",
        "/// ``emitAtlanYaml = false`` kept atlan.yaml by hand.\n",
        "/*\nemitAppYaml = false\n*/\n",
        'description = "emitAppYaml = false"\n',
        "myEmitAppYaml = false\n",
    ],
    ids=["true", "comment", "doc-comment", "block-comment", "string", "other-name"],
)
def test_k037_contract_without_an_opt_out_is_clean(tmp_path: Path, text: str) -> None:
    assert _k037(tmp_path, {"contract/app.pkl": text}) == []


def test_k037_ignores_pkl_the_toolkit_wrote(tmp_path: Path) -> None:
    files = {"contract/generated/miner/input.pkl": "emitAppYaml = false\n"}
    assert _k037(tmp_path, files) == []


def test_k037_reports_each_opt_out_and_suppresses_per_line(tmp_path: Path) -> None:
    findings = _k037(
        tmp_path,
        {
            "contract/app.pkl": (
                "// conformance: ignore[K037] waiting for a tracked toolkit change\n"
                "emitAtlanYaml = false\n"
                "\n"
                "emitAppYaml: Boolean = false\n"
            )
        },
    )
    assert [(f.discriminator, f.suppressed) for f in findings] == [
        ("emitAtlanYaml", True),
        ("emitAppYaml", False),
    ]


def test_k037_bootstrap_workflow_is_clean(tmp_path: Path) -> None:
    """Commented-out inputs, and another workflow's own input, are not opt-outs."""
    files = {".github/workflows/generated-freshness.yaml": _WORKFLOW}
    assert _k037(tmp_path, files) == []


@pytest.mark.parametrize(
    "inputs",
    [
        "    with:\n      check-freshness: false\n",
        '    with:\n      pkl-version: ""\n      check-freshness: "false"  # by hand\n',
        "    with: { check-freshness: false }\n",
        "    with:\n      check-freshness: ${{ false }}\n",
    ],
    ids=["plain", "quoted", "flow", "expression"],
)
def test_k037_check_freshness_false_fires(tmp_path: Path, inputs: str) -> None:
    workflow = _WORKFLOW + inputs
    (finding,) = _k037(tmp_path, {".github/workflows/freshness.yml": workflow})
    assert finding.file == ".github/workflows/freshness.yml"
    assert "check-freshness" in workflow.splitlines()[finding.line - 1]
    assert not finding.suppressed


def test_k037_check_freshness_before_uses_and_suppression(tmp_path: Path) -> None:
    workflow = (
        "jobs:\n"
        "  freshness:\n"
        "    with:\n"
        "      # conformance: ignore[K037] waiting for a tracked toolkit change\n"
        "      check-freshness: false\n"
        "    uses: atlanhq/application-sdk/.github/workflows/generated-freshness.yaml@v1\n"
        "  later:\n"
        "    runs-on: ubuntu-latest\n"
    )
    (finding,) = _k037(tmp_path, {".github/workflows/freshness.yaml": workflow})
    assert finding.line == 5
    assert finding.suppressed


def test_k037_check_freshness_true_is_clean(tmp_path: Path) -> None:
    workflow = _WORKFLOW + "    with:\n      check-freshness: true\n"
    assert _k037(tmp_path, {".github/workflows/freshness.yaml": workflow}) == []


# ---------------------------------------------------------------------------
# Metadata and helpers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("rule_id", ["K036", "K037"])
def test_rules_block_app_repos(rule_id: str) -> None:
    rule = get_rule(rule_id)
    assert rule.tier is EnforcementTier.BLOCK
    assert rule.scope is RuleScope.APP


@pytest.mark.parametrize(
    ("script", "expected"),
    [
        ("a; b\nc", [("a", ";"), ("b", "\n"), ("c", "")]),
        ("a && b || c | d &", [("a", "&&"), ("b", "||"), ("c", "|"), ("d", "&")]),
        ("a 'x;y' \"p && q\" # note; z", [("a 'x;y' \"p && q\"", "")]),
        ('A="$(f "x)" | g)"; b', [('A="$(f "x)" | g)"', ";"), ("b", "")]),
        ("(cd x && y); z", [("(cd x && y)", ";"), ("z", "")]),
        ("a \\\n  b", [("a    b", "")]),
        ("a >/dev/null 2>&1 && b", [("a >/dev/null 2>&1", "&&"), ("b", "")]),
        ("a#b\n\n# only a comment\n", [("a#b", "\n")]),
        ("a 'unterminated", [("a 'unterminated", "")]),
        ("a \\; b", [("a \\; b", "")]),
    ],
)
def test_shell_commands(script: str, expected: list[tuple[str, str]]) -> None:
    assert shell_commands(script) == [ShellCommand(*e) for e in expected]


@pytest.mark.parametrize(
    ("text", "line"),
    [
        ("[tool.poe.tasks]\na = 'x'\ngenerate = 'y'\n", 3),
        ("[tool.poe.tasks]\ngenerate.shell = 'y'\n", 2),
        ('[tool.poe.tasks]\n"generate" = "y"\n', 2),
        ("[tool.poe.tasks]\n\n[tool.poe.tasks.generate]\nshell = 'y'\n", 3),
        ("[tool.x]\ngenerate = 'y'\n\n[tool.poe.tasks]\nstart = 'y'\n", 4),
        ("[tool.poe.tasks.generate-docs]\ncmd = 'y'\n", 1),
    ],
)
def test_poe_task_line(text: str, line: int) -> None:
    assert poe_task_line(text, "generate") == line
