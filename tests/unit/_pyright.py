"""Run pyright on author code under the repo's own ``[tool.pyright]`` rules.

``[tool.pyright]`` excludes ``tests``, so a snippet an app author copies from
the docs or a skill is never type-checked by the SDK's own pyright run. These
helpers write such a snippet into a temporary project carrying the repo's
rules and report what pyright says about it, so a test can hold the snippet
to the same bar (conformance D008: ``standard`` or stricter) the author's CI
will.
"""

from __future__ import annotations

import subprocess
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

import msgspec

REPO = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class PyrightReport:
    """What pyright found in a temporary project."""

    files_analyzed: int
    # ``path:line: message (rule)``, path relative to the project root.
    errors: list[str]


def pyright_config() -> dict[str, object]:
    """The repo's pyright rules, scoped to a temporary project instead of the SDK."""
    pyproject = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    config: dict[str, object] = dict(pyproject["tool"]["pyright"])
    # The interpreter is passed on the command line, so the repo-relative venv
    # settings would only point pyright at the wrong place.
    for key in ("venvPath", "venv", "exclude", "include", "extraPaths"):
        config.pop(key, None)
    # An app's requires-python floor; Linux, as the app ships on it.
    config["pythonVersion"] = "3.11"
    config["pythonPlatform"] = "Linux"
    return config


def run_pyright(project: Path, files: dict[str, str]) -> PyrightReport:
    """Write ``files`` (relative path -> source) under ``project`` and run pyright there."""
    for rel, code in files.items():
        path = project / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(code, encoding="utf-8")
    (project / "pyrightconfig.json").write_text(
        msgspec.json.encode(pyright_config()).decode(), encoding="utf-8"
    )

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pyright",
            "--outputjson",
            "--pythonpath",
            sys.executable,
            "--project",
            str(project),
        ],
        capture_output=True,
        text=True,
        cwd=project,
        timeout=300,
        check=False,
    )
    # 0: no errors, 1: errors reported. Anything else is pyright failing to run.
    assert result.returncode in (0, 1), result.stderr or result.stdout[:2000]
    report = msgspec.json.decode(result.stdout)
    errors = [
        f"{Path(d['file']).relative_to(project).as_posix()}:"
        f"{d['range']['start']['line'] + 1}: {d['message']} ({d.get('rule', '')})"
        for d in report["generalDiagnostics"]
        if d["severity"] == "error"
    ]
    return PyrightReport(
        files_analyzed=report["summary"]["filesAnalyzed"], errors=errors
    )
