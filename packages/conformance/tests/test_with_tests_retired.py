"""`with-tests` is gone from the reusable, the detect action and the CLI.

Conformance checks that the preflight scenarios are defined; whether they
pass is the test gate's measure. So no conformance leg syncs an environment
or runs pytest. The detect action's `with-tests` input and the CLI's
`--with-tests` / `--preflight-report` / `--test-timeout` / `--test-python`
flags were removed in v0.40.0. The reusable kept a no-op input until SDK
v3.68.0 (FND-6156), once no caller in the fleet passed it.

Each link is asserted off the parsed YAML and the real function, so the
switch cannot come back at one level and flow into the next.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest
import yaml

from conformance.bootstrap.render import render
from conformance.suite.runner import main

_REPO_ROOT = Path(__file__).resolve().parents[3]
_SUITE = _REPO_ROOT / ".github/workflows/conformance-reusable.yaml"
_INPUT = "with-tests"


def _suite_doc() -> dict[str, Any]:
    return yaml.safe_load(_SUITE.read_text(encoding="utf-8"))


def _load_build_args_module() -> Any:
    path = _REPO_ROOT / ".github/scripts/build_conformance_args.py"
    spec = importlib.util.spec_from_file_location("_bca", path)
    assert spec is not None and spec.loader is not None, path
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_reusable_no_longer_declares_the_input() -> None:
    # `on:` parses as the boolean True in YAML 1.1.
    assert _INPUT not in _suite_doc()[True]["workflow_call"]["inputs"]


def test_the_reusable_reads_the_input_nowhere() -> None:
    body = _SUITE.read_text(encoding="utf-8")
    assert f"inputs.{_INPUT}" not in body


def test_no_conformance_series_but_dependencies_syncs_an_environment() -> None:
    detect = [
        step
        for job in _suite_doc()["jobs"].values()
        for step in job.get("steps", [])
        if str(step.get("uses", "")).endswith("/run-conformance-detect")
    ]
    assert detect, "no run-conformance-detect steps in the suite"
    synced = {
        step["with"]["series"]
        for step in detect
        if str(step["with"].get("needs-env", "")) == "true"
    }
    assert synced == {"D"}, synced


def test_the_detect_action_no_longer_declares_the_input() -> None:
    action = yaml.safe_load(render("run-conformance-detect-action.yaml"))
    assert _INPUT not in action["inputs"]
    for step in action["runs"]["steps"]:
        env = step.get("env") or {}
        assert "WITH_TESTS" not in env, step.get("name")
        assert all(_INPUT not in str(value) for value in env.values()), step.get("name")


def test_the_arg_builder_never_emits_with_tests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_build_args_module()
    monkeypatch.setenv("WITH_TESTS", "true")
    assert "--with-tests" not in module.build_args("F", "preflight")


@pytest.mark.parametrize(
    "flag",
    [
        ["--with-tests"],
        ["--test-timeout", "5"],
        ["--test-python", "python"],
        ["--preflight-report", "report.json"],
    ],
)
def test_the_removed_cli_flags_are_rejected(
    flag: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--repo", str(tmp_path), "--series", "F", *flag])
    assert exc.value.code == 2
    assert flag[0] in capsys.readouterr().err
