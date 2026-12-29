"""Tests for K038 PostGenerateHook (FND-6584)."""

from __future__ import annotations

from pathlib import Path

import pytest

from conformance.suite.checks.post_generate_hook import discover, scan_all
from conformance.suite.schema.findings import Finding

_EVAL = '"$PKL" eval --project-dir contract -m . contract/app.pkl'
_HOOK = "contract/post-generate.sh"


def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    for rel, content in {"contract/app.pkl": "", **files}.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return tmp_path


def _task(*commands: str) -> str:
    body = "".join(f"  {c}\n" for c in commands)
    return f"[tool.poe.tasks]\ngenerate.shell = '''\n{body}'''\n"


def _scan(root: Path) -> list[Finding]:
    findings = scan_all(discover(root), root)
    assert all(f.rule_id == "K038" for f in findings)
    return findings


def _where(root: Path) -> list[tuple[str, int]]:
    return [(f.file, f.line) for f in _scan(root)]


def test_standard_task_is_clean(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "pyproject.toml": _task(
                "set -e",
                'PKL="$(python -m application_sdk.dev.pkl path)"',
                _EVAL,
                "uvx ruff==0.15.0 check --fix --quiet --force-exclude app/generated",
                "uvx ruff==0.15.0 format --force-exclude app/generated",
            )
        },
    )
    assert _scan(root) == []


def test_repo_without_contract_is_skipped(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(_task(f"sh {_HOOK}"))
    assert _scan(tmp_path) == []


def test_contract_without_pyproject_is_clean(tmp_path: Path) -> None:
    assert _scan(_repo(tmp_path, {})) == []


@pytest.mark.parametrize(
    "name", ["post-generate.sh", "post_generate.py", "post-generate.py"]
)
def test_hook_file_fires(tmp_path: Path, name: str) -> None:
    assert _where(_repo(tmp_path, {f"contract/{name}": "true\n"})) == [
        (f"contract/{name}", 1)
    ]


def test_hook_and_its_task_line_are_two_findings(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            _HOOK: "python contract/templates/merge.py\n",
            "pyproject.toml": _task(_EVAL, f"sh {_HOOK}"),
        },
    )
    assert _where(root) == [(_HOOK, 1), ("pyproject.toml", 4)]


@pytest.mark.parametrize(
    "command",
    [
        f"sh {_HOOK}",
        f"bash ./{_HOOK}",
        f"test -x {_HOOK} && {_HOOK} || true",
        f'sh "$PWD/{_HOOK}"',
    ],
)
def test_task_naming_a_deleted_hook_still_fires(tmp_path: Path, command: str) -> None:
    root = _repo(tmp_path, {"pyproject.toml": _task(_EVAL, command)})
    assert _where(root) == [("pyproject.toml", 4)]


@pytest.mark.parametrize(
    "tasks",
    [
        'generate.cmd = "sh contract/post-generate.sh"',
        'generate = "sh contract/post-generate.sh"',
        'generate = ["evaluate", "hook"]\nhook = "sh contract/post-generate.sh"\n'
        'evaluate = "true"',
        'generate.sequence = [{ ref = "hook" }]\nhook = "sh contract/post-generate.sh"',
        'generate = { cmd = "true", deps = ["hook"] }\n'
        'hook = "sh contract/post-generate.sh"',
        'generate = { cmd = "true", uses = { X = "hook" } }\n'
        'hook = "sh contract/post-generate.sh"',
    ],
)
def test_every_task_shape_is_followed(tmp_path: Path, tasks: str) -> None:
    root = _repo(tmp_path, {"pyproject.toml": f"[tool.poe.tasks]\n{tasks}\n"})
    assert len(_scan(root)) == 1


def test_tasks_that_refer_to_each_other_terminate(tmp_path: Path) -> None:
    tasks = '[tool.poe.tasks]\ngenerate = ["again"]\nagain = ["generate"]\n'
    assert _scan(_repo(tmp_path, {"pyproject.toml": tasks})) == []


def test_comment_and_unrelated_task_do_not_fire(tmp_path: Path) -> None:
    pyproject = (
        _task(f"# there is no {_HOOK} any more", _EVAL)
        + f'other.shell = "sh {_HOOK}"\n'
    )
    assert _scan(_repo(tmp_path, {"pyproject.toml": pyproject})) == []


@pytest.mark.parametrize(
    "script",
    [
        'cp "$TMP/atlan.yaml" "$TMP/app.yaml" .\n',
        "cp contract/form.json app/generated/form.json\n",
        'for d in a b; do cp "$d"/* "app/generated/$d/"; done\n',
        "jq . contract/m.json > app/generated/manifest.json\n",
        "sed -i '' 's/a/b/' atlan.yaml\n",
        "echo x | tee app.yaml\n",
        'mv out.json "$ROOT/app/generated/out.json"\n',
    ],
)
def test_shell_script_that_writes_output_fires(tmp_path: Path, script: str) -> None:
    root = _repo(
        tmp_path,
        {
            "scripts/patch.sh": script,
            "pyproject.toml": _task(_EVAL, "bash scripts/patch.sh"),
        },
    )
    assert _where(root) == [("pyproject.toml", 4)]


@pytest.mark.parametrize(
    ("script", "command"),
    [
        (
            'from pathlib import Path\nPath("app/generated/m.json").write_text("")\n',
            "python scripts/patch.py",
        ),
        (
            'import shutil\nshutil.copy("contract/a.yaml", "atlan.yaml")\n',
            "uv run python scripts/patch.py",
        ),
        (
            "import sys\nopen(sys.argv[1], 'w').write('')\n",
            "python scripts/patch.py app/generated/m.json",
        ),
    ],
)
def test_python_script_that_writes_output_fires(
    tmp_path: Path, script: str, command: str
) -> None:
    root = _repo(
        tmp_path,
        {"scripts/patch.py": script, "pyproject.toml": _task(_EVAL, command)},
    )
    assert _where(root) == [("pyproject.toml", 4)]


@pytest.mark.parametrize(
    ("name", "script"),
    [
        ("check.sh", "# cp a app/generated/a\ngit diff --exit-code app/generated\n"),
        ("check.sh", "cp app/generated/manifest.json /tmp/copy.json\n"),
        ("check.py", 'import json\njson.load(open("app/generated/manifest.json"))\n'),
        (
            "check.py",
            '"""Reads app/generated/manifest.json."""\n'
            'from pathlib import Path\nPath("report.txt").write_text("ok")\n',
        ),
    ],
)
def test_script_that_does_not_write_output_is_clean(
    tmp_path: Path, name: str, script: str
) -> None:
    root = _repo(
        tmp_path,
        {
            f"scripts/{name}": script,
            "pyproject.toml": _task(
                _EVAL, f"{'sh' if name.endswith('.sh') else 'python'} scripts/{name}"
            ),
        },
    )
    assert _scan(root) == []


def test_script_before_the_eval_is_clean_unless_it_evaluates(tmp_path: Path) -> None:
    write = "cp contract/a.json app/generated/a.json\n"
    pyproject = _task("sh scripts/first.sh", _EVAL)
    before = _repo(
        tmp_path / "a", {"scripts/first.sh": write, "pyproject.toml": pyproject}
    )
    assert _scan(before) == []

    evaluates = "pkl eval -m /tmp/out contract/app.pkl\n" + write
    itself = _repo(
        tmp_path / "b", {"scripts/first.sh": evaluates, "pyproject.toml": pyproject}
    )
    assert _where(itself) == [("pyproject.toml", 3)]


def test_suppressions(tmp_path: Path) -> None:
    ignore = "# conformance: ignore[K038] waits for a toolkit release"
    root = _repo(
        tmp_path,
        {
            _HOOK: f"#!/bin/sh\n{ignore}\ntrue\n",
            "pyproject.toml": _task(_EVAL, ignore, f"sh {_HOOK}"),
        },
    )
    findings = _scan(root)
    assert len(findings) == 2
    assert all(f.suppressed for f in findings)
    assert {f.suppression_justification for f in findings} == {
        "waits for a toolkit release"
    }
