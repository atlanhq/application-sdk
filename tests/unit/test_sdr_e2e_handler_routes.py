"""Tests for the sdr-e2e action's CI-only handler-routes launcher.

It lives here, not under ``.github/scripts/tests``, because it breaks when the
SDK changes: it replaces ``_env.sdr_handler_routes_enabled`` and rewrites the
launch line of ``entrypoint.sh``.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from application_sdk import _env

REPO_ROOT = Path(__file__).resolve().parents[2]
LAUNCHER_DIR = REPO_ROOT / ".github/actions/sdr-e2e/handler-routes"


def _stub(path: Path, body: str) -> None:
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)


def _run_entrypoint(
    tmp_path: Path, image_entrypoint: Path
) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _stub(bin_dir / "daprd", "exec sleep 30")
    _stub(bin_dir / "uv", f'echo "$@" >> "{tmp_path}/uv.log"')
    return subprocess.run(
        ["sh", str(LAUNCHER_DIR / "entrypoint.sh")],
        env={
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "TMPDIR": str(tmp_path),
            "SDR_E2E_IMAGE_ENTRYPOINT": str(image_entrypoint),
        },
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


@pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("sh") is None,
    reason="entrypoint.sh is a POSIX shell script; needs a POSIX shell",
)
class TestEntrypoint:
    def test_swaps_only_the_python_launch_of_the_shipped_entrypoint(
        self, tmp_path: Path
    ) -> None:
        shipped = REPO_ROOT / "entrypoint.sh"

        result = _run_entrypoint(tmp_path, shipped)

        assert result.returncode == 0, result.stderr
        launch = f"python {LAUNCHER_DIR}/launch.py"
        assert (tmp_path / "uv.log").read_text().splitlines()[-1].strip() == (
            f"run --no-sync {launch}"
        )
        patched = (tmp_path / "entrypoint-handler-routes.sh").read_text()
        assert patched.replace(launch, "python -m application_sdk.main") == (
            shipped.read_text()
        )

    def test_fails_when_the_image_has_another_entrypoint(self, tmp_path: Path) -> None:
        other = tmp_path / "other.sh"
        other.write_text("exec python main.py\n")

        result = _run_entrypoint(tmp_path, other)

        assert result.returncode == 1
        assert "serve-handler-routes needs" in result.stderr


def test_launcher_serves_the_routes_on_an_sdr_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENABLE_ATLAN_UPLOAD", "true")
    # Re-set to itself so monkeypatch undoes the launcher's replacement.
    monkeypatch.setattr(
        _env, "sdr_handler_routes_enabled", _env.sdr_handler_routes_enabled
    )
    monkeypatch.setattr(sys, "path", list(sys.path))
    assert _env.sdr_handler_routes_enabled() is False
    spec = importlib.util.spec_from_file_location("launch", LAUNCHER_DIR / "launch.py")
    assert spec is not None and spec.loader is not None
    launch = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launch)

    with patch("runpy.run_module") as run_module:
        launch.main()

    assert _env.sdr_handler_routes_enabled() is True
    assert sys.path[0] == os.getcwd()
    run_module.assert_called_once_with(
        "application_sdk.main", run_name="__main__", alter_sys=True
    )
