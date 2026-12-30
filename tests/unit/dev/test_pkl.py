"""Unit tests for ``application_sdk.dev.pkl``.

Covers the platform→asset mapping, the caching/retry behaviour of the download
(stubbed — no binary is ever fetched), version parsing, and each CLI subcommand.
"""

from __future__ import annotations

import os
import stat
import urllib.error
from collections.abc import Iterator
from pathlib import Path
from typing import ClassVar
from unittest.mock import MagicMock, patch

import pytest

from application_sdk.dev import pkl as pkl_mod
from application_sdk.dev._pkl_errors import (
    PklDownloadError,
    UnsupportedPklPlatformError,
)
from application_sdk.pkl_version import GENERATED_RUFF_VERSION, PKL_VERSION
from tests.unit.private_stdlib import private_stdlib


class TestPlatformKey:
    """The asset names are enumerated, not templated: Linux/macOS spell 64-bit
    ARM ``aarch64`` (Dapr spells the same thing ``arm64``) and Windows publishes
    amd64 only."""

    @pytest.mark.parametrize(
        ("sys_name", "machine", "expected_asset"),
        [
            ("Linux", "x86_64", "pkl-linux-amd64"),
            ("Linux", "aarch64", "pkl-linux-aarch64"),
            ("Darwin", "arm64", "pkl-macos-aarch64"),
            ("Darwin", "x86_64", "pkl-macos-amd64"),
            ("Windows", "AMD64", "pkl-windows-amd64.exe"),
        ],
    )
    def test_supported_platforms(
        self, sys_name: str, machine: str, expected_asset: str
    ) -> None:
        with (
            patch("platform.system", return_value=sys_name),
            patch("platform.machine", return_value=machine),
        ):
            assert pkl_mod.asset_name() == expected_asset

    def test_unsupported_arch_raises(self) -> None:
        with (
            patch("platform.system", return_value="Linux"),
            patch("platform.machine", return_value="riscv64"),
            pytest.raises(UnsupportedPklPlatformError),
        ):
            pkl_mod.platform_key()

    def test_unsupported_os_raises(self) -> None:
        with (
            patch("platform.system", return_value="FreeBSD"),
            patch("platform.machine", return_value="x86_64"),
            pytest.raises(UnsupportedPklPlatformError),
        ):
            pkl_mod.platform_key()

    def test_arm64_windows_has_no_asset(self) -> None:
        # pkl publishes no aarch64 Windows build. The arch normalises fine, so
        # only the (os, arch) lookup catches it — a templated asset name would
        # have produced a URL that 404s at download time instead.
        with (
            patch("platform.system", return_value="Windows"),
            patch("platform.machine", return_value="ARM64"),
            pytest.raises(UnsupportedPklPlatformError),
        ):
            pkl_mod.platform_key()


class TestAssetUrl:
    def test_url_names_the_pinned_version(self) -> None:
        with (
            patch("platform.system", return_value="Linux"),
            patch("platform.machine", return_value="x86_64"),
        ):
            url = pkl_mod.asset_url()
        assert url == (
            f"https://github.com/apple/pkl/releases/download/{PKL_VERSION}/pkl-linux-amd64"
        )

    def test_explicit_version_overrides(self) -> None:
        with (
            patch("platform.system", return_value="Linux"),
            patch("platform.machine", return_value="x86_64"),
        ):
            assert "0.28.2" in pkl_mod.asset_url("0.28.2")


class TestEnsurePkl:
    def test_downloads_once_then_reuses_the_cache(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(pkl_mod, "_cache_dir", lambda version: tmp_path / version)
        calls: list[tuple[str, Path]] = []

        def fake_download(url: str, target: Path) -> None:
            calls.append((url, target))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("#!/bin/sh\n", encoding="utf-8")

        monkeypatch.setattr(pkl_mod, "_download", fake_download)
        monkeypatch.setattr(pkl_mod, "_pkl_runs", lambda binary, version: True)
        first = pkl_mod.ensure_pkl("0.32.1")
        second = pkl_mod.ensure_pkl("0.32.1")
        # Derive the filename rather than hardcoding "pkl": on Windows the
        # cached binary is `pkl.exe` (pkl publishes `pkl-windows-amd64.exe`),
        # so a literal here passes on POSIX and reds every Windows leg.
        expected = tmp_path / "0.32.1" / pkl_mod._binary_name()
        assert first == second == expected
        assert len(calls) == 1

    def test_cache_is_keyed_by_version(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A bump must be a fresh download, not an overwrite — otherwise two
        # pins cannot coexist and a stale binary answers for the new version.
        monkeypatch.setattr(pkl_mod, "_cache_dir", lambda version: tmp_path / version)
        monkeypatch.setattr(
            pkl_mod,
            "_download",
            lambda url, target: (
                (
                    target.parent.mkdir(parents=True, exist_ok=True),
                    target.write_text("x", encoding="utf-8"),
                )
                and None
            ),
        )
        monkeypatch.setattr(pkl_mod, "_pkl_runs", lambda binary, version: True)
        a = pkl_mod.ensure_pkl("0.27.2")
        b = pkl_mod.ensure_pkl("0.32.1")
        assert a != b
        assert a.parent.name == "0.27.2"
        assert b.parent.name == "0.32.1"

    def test_a_cached_binary_that_does_not_run_is_replaced(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A cache written before downloads were atomic — or damaged since —
        can hold a truncated binary; it used to be trusted on every run."""
        monkeypatch.setattr(pkl_mod, "_cache_dir", lambda version: tmp_path / version)
        stale = tmp_path / "0.32.1" / pkl_mod._binary_name()
        stale.parent.mkdir(parents=True)
        stale.write_text("truncated", encoding="utf-8")
        calls: list[Path] = []

        def fake_download(url: str, target: Path) -> None:
            assert not target.exists(), "the broken binary was not removed first"
            calls.append(target)
            target.write_text("fresh", encoding="utf-8")

        monkeypatch.setattr(pkl_mod, "_download", fake_download)
        monkeypatch.setattr(pkl_mod, "_pkl_runs", lambda binary, version: False)
        assert pkl_mod.ensure_pkl("0.32.1") == stale
        assert calls == [stale]
        assert stale.read_text(encoding="utf-8") == "fresh"


class TestPklRuns:
    @pytest.mark.parametrize(
        ("returncode", "stdout", "expected"),
        [
            (0, "Pkl 0.32.1 (macOS 26.4, native)", True),
            (0, "Pkl 0.27.2 (macOS 26.4, native)", False),
            (1, "Pkl 0.32.1 (macOS 26.4, native)", False),
        ],
    )
    def test_checks_exit_and_version(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        returncode: int,
        stdout: str,
        expected: bool,
    ) -> None:
        with private_stdlib(pkl_mod, "subprocess") as local_subprocess:
            monkeypatch.setattr(
                local_subprocess,
                "run",
                lambda *_a, **_k: MagicMock(returncode=returncode, stdout=stdout),
            )
            assert pkl_mod._pkl_runs(tmp_path / "pkl", "0.32.1") is expected

    def test_false_when_not_executable(self, tmp_path: Path) -> None:
        garbage = tmp_path / "pkl"
        garbage.write_text("truncated", encoding="utf-8")
        assert pkl_mod._pkl_runs(garbage, "0.32.1") is False


class TestDownload:
    """``_download`` goes through the shared ``_download.fetch_release_asset``;
    the network fetch itself (``pkl._fetch``) is stubbed."""

    @pytest.fixture(autouse=True)
    def _no_backoff(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(pkl_mod, "_DOWNLOAD_BACKOFF_SECONDS", 0.0)

    def test_renames_into_place_leaving_no_partial(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        target = tmp_path / "cache" / "pkl"
        monkeypatch.setattr(
            pkl_mod,
            "_fetch",
            lambda url, dest: dest.write_text("binary", encoding="utf-8"),
        )
        pkl_mod._download("https://example.invalid/pkl", target)
        assert target.read_text(encoding="utf-8") == "binary"
        # Nothing staged is left behind: a truncated fetch must not survive as
        # a cached binary every later run would execute.
        assert sorted(p.name for p in target.parent.iterdir()) == ["pkl"]

    @pytest.mark.skipif(
        os.name == "nt",
        reason=(
            "os.chmod on Windows honours only the read-only flag, so S_IXUSR is "
            "never set there however _download chmods — Windows decides "
            "executability by extension, which is why the cached binary is "
            "pkl.exe. The bit is load-bearing on POSIX only, so assert it there "
            "rather than weakening the assertion for every platform."
        ),
    )
    def test_marks_the_binary_executable_on_posix(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        target = tmp_path / "cache" / "pkl"
        monkeypatch.setattr(
            pkl_mod,
            "_fetch",
            lambda url, dest: dest.write_text("binary", encoding="utf-8"),
        )
        pkl_mod._download("https://example.invalid/pkl", target)
        assert target.stat().st_mode & stat.S_IXUSR

    def test_retries_then_succeeds(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        attempts = {"n": 0}

        def flaky(url: str, dest: Path) -> None:
            attempts["n"] += 1
            if attempts["n"] < 3:
                raise urllib.error.HTTPError(url, 503, "Unavailable", {}, None)  # pyright: ignore[reportArgumentType]
            dest.write_text("binary", encoding="utf-8")

        monkeypatch.setattr(pkl_mod, "_fetch", flaky)
        pkl_mod._download("https://example.invalid/pkl", tmp_path / "pkl")
        assert attempts["n"] == 3

    def test_raises_typed_error_when_retries_exhaust(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            pkl_mod, "_fetch", MagicMock(side_effect=ConnectionResetError("reset"))
        )
        with pytest.raises(PklDownloadError) as exc:
            pkl_mod._download("https://example.invalid/pkl", tmp_path / "pkl")
        assert exc.value.attempts == pkl_mod._DOWNLOAD_MAX_ATTEMPTS
        assert list(tmp_path.iterdir()) == []

    def test_a_wrong_pin_fails_after_one_attempt(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A 404 is a pin with no such asset: retrying it only delays the
        error (it used to cost 3 attempts and 10s of sleeps)."""
        fetch = MagicMock(
            side_effect=urllib.error.HTTPError("u", 404, "Not Found", {}, None)  # pyright: ignore[reportArgumentType]
        )
        monkeypatch.setattr(pkl_mod, "_fetch", fetch)
        with pytest.raises(PklDownloadError) as exc:
            pkl_mod._download("https://example.invalid/pkl", tmp_path / "pkl")
        assert fetch.call_count == 1
        assert exc.value.attempts == 1

    def test_fetch_is_bounded_by_a_timeout(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The pkl fetch passes a socket timeout: ``urlretrieve`` took none, so
        a stalled connection hung ``poe generate`` with no message."""
        seen: dict[str, float] = {}

        def fake_fetch_to_file(url: str, dest: Path, *, timeout: float) -> None:
            seen["timeout"] = timeout

        monkeypatch.setattr(pkl_mod, "fetch_to_file", fake_fetch_to_file)
        pkl_mod._fetch("https://example.invalid/pkl", tmp_path / "pkl")
        assert seen["timeout"] == pkl_mod._DOWNLOAD_TIMEOUT_SECONDS > 0


class TestVersionReading:
    @pytest.mark.parametrize(
        ("banner", "expected"),
        [
            ("Pkl 0.32.1 (macOS 26.4, native)", "0.32.1"),
            ("Pkl 0.27.2 (Linux 6.8, native)", "0.27.2"),
            ("0.32.1", "0.32.1"),
            ("Pkl 0.33.0-rc.1 (Linux, native)", "0.33.0-rc.1"),
        ],
    )
    def test_parse_version(self, banner: str, expected: str) -> None:
        assert pkl_mod.parse_version(banner) == expected

    def test_parse_version_returns_none_when_absent(self) -> None:
        assert pkl_mod.parse_version("command not found") is None

    def test_runtime_version_none_when_binary_missing(self) -> None:
        with patch("subprocess.run", side_effect=OSError):
            assert pkl_mod.runtime_version("pkl") is None

    def test_runtime_version_none_on_nonzero_exit(self) -> None:
        with patch(
            "subprocess.run",
            return_value=MagicMock(returncode=1, stdout=""),
        ):
            assert pkl_mod.runtime_version("pkl") is None

    def test_runtime_version_reads_stdout(self) -> None:
        with patch(
            "subprocess.run",
            return_value=MagicMock(returncode=0, stdout="Pkl 0.32.1 (Linux, native)"),
        ):
            assert pkl_mod.runtime_version("pkl") == "0.32.1"


class TestCli:
    def test_print_version(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert pkl_mod.main(["print-version"]) == 0
        assert capsys.readouterr().out.strip() == PKL_VERSION

    def test_path_prints_the_cached_binary(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.setattr(pkl_mod, "ensure_pkl", lambda: tmp_path / "pkl")
        assert pkl_mod.main(["path"]) == 0
        assert capsys.readouterr().out.strip() == str(tmp_path / "pkl")

    def test_path_puts_nothing_but_the_path_on_stdout(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Download progress goes to stderr, never stdout.

        The documented call shape captures stdout —
        ``PKL="$(python -m application_sdk.dev.pkl path)"`` — so one progress
        line on stdout makes the captured value a multi-line string and the
        next command fails with a path that does not exist. The SDK logger
        writes to stdout (right for app runtime, where the collector reads it
        for OTel), which is why this module reports on stderr instead.
        """
        binary = tmp_path / "0.32.1" / "pkl"

        def fake_ensure() -> Path:
            pkl_mod._progress("Downloading pkl 0.32.1 for linux/amd64 …")
            pkl_mod._progress(f"pkl 0.32.1 cached at {binary}")
            return binary

        monkeypatch.setattr(pkl_mod, "ensure_pkl", fake_ensure)
        assert pkl_mod.main(["path"]) == 0
        captured = capsys.readouterr()
        assert captured.out == f"{binary}\n"
        assert "Downloading pkl" in captured.err

    def test_run_forwards_args_and_returns_the_exit_code(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        binary = tmp_path / "pkl"
        monkeypatch.setattr(pkl_mod, "ensure_pkl", lambda: binary)
        seen: list[list[str]] = []

        def fake_run(cmd: list[str]) -> MagicMock:
            seen.append(cmd)
            return MagicMock(returncode=3)

        monkeypatch.setattr(pkl_mod.subprocess, "run", fake_run)
        code = pkl_mod.main(
            ["run", "--", "eval", "--project-dir", "contract", "contract/app.pkl"]
        )
        assert code == 3
        # The `--` separator is consumed, not handed to pkl as an argument.
        assert seen == [
            [str(binary), "eval", "--project-dir", "contract", "contract/app.pkl"]
        ]

    def test_run_without_the_separator_also_works(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        binary = tmp_path / "pkl"
        monkeypatch.setattr(pkl_mod, "ensure_pkl", lambda: binary)
        seen: list[list[str]] = []
        monkeypatch.setattr(
            pkl_mod.subprocess,
            "run",
            lambda cmd: (seen.append(cmd), MagicMock(returncode=0))[1],
        )
        assert pkl_mod.main(["run", "eval", "contract/app.pkl"]) == 0
        assert seen == [[str(binary), "eval", "contract/app.pkl"]]

    def test_check_passes_when_path_pkl_matches(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setattr(pkl_mod, "runtime_version", lambda binary: PKL_VERSION)
        assert pkl_mod.main(["check"]) == 0
        assert "matches the SDK pin" in capsys.readouterr().out

    def test_check_fails_on_skew(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setattr(pkl_mod, "runtime_version", lambda binary: "0.27.2")
        assert pkl_mod.main(["check"]) == 1
        err = capsys.readouterr().err
        assert "version skew" in err
        assert "0.27.2" in err and PKL_VERSION in err

    def test_check_warn_reports_skew_without_failing(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # --warn exists so wiring the check into an app's `poe generate` cannot
        # break the very command the developer is running.
        monkeypatch.setattr(pkl_mod, "runtime_version", lambda binary: "0.27.2")
        assert pkl_mod.main(["check", "--warn"]) == 0
        assert "version skew" in capsys.readouterr().err

    def test_check_reports_absent_pkl_separately_from_skew(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setattr(pkl_mod, "runtime_version", lambda binary: None)
        assert pkl_mod.main(["check"]) == 1
        err = capsys.readouterr().err
        assert "not found on PATH" in err
        assert "skew" not in err


class TestGenerate:
    """``generate`` is an app's whole ``poe generate`` task."""

    EVAL: ClassVar[list[str]] = [
        str(Path("/cache/pkl")),
        "eval",
        "--project-dir",
        "contract",
        "-m",
        ".",
        "contract/app.pkl",
    ]
    RUFF: ClassVar[list[str]] = ["/bin/uvx", f"ruff=={GENERATED_RUFF_VERSION}"]
    # By name: ruff skips a folder that the app's ``include`` leaves out, and CI
    # passes files, so a folder here would leave output CI reports as stale.
    FILES: ClassVar[list[str]] = [
        "app/generated/_e2e_base.py",
        "app/generated/crawler/_input.py",
    ]
    CHECK: ClassVar[list[str]] = [
        *RUFF,
        "check",
        "--fix",
        "--quiet",
        "--force-exclude",
        *FILES,
    ]
    FORMAT: ClassVar[list[str]] = [*RUFF, "format", "--force-exclude", *FILES]

    @pytest.fixture
    def app(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
        """An app repo root with a contract and nested generated Python."""
        (tmp_path / "contract").mkdir()
        (tmp_path / "contract" / "app.pkl").write_text("")
        generated = tmp_path / "app" / "generated" / "crawler"
        generated.mkdir(parents=True)
        (generated / "_input.py").write_text("")
        (generated.parent / "_e2e_base.py").write_text("")
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(pkl_mod, "ensure_pkl", lambda: Path("/cache/pkl"))
        with private_stdlib(pkl_mod, "shutil") as local_shutil:
            monkeypatch.setattr(local_shutil, "which", lambda name: f"/bin/{name}")
            yield tmp_path

    @staticmethod
    def _record(monkeypatch: pytest.MonkeyPatch, *codes: int) -> list[list[str]]:
        """Stub ``subprocess.run`` to return *codes* in turn; return the calls."""
        calls: list[list[str]] = []
        results = iter(codes)

        def fake_run(cmd: list[str]) -> MagicMock:
            calls.append(cmd)
            return MagicMock(returncode=next(results))

        monkeypatch.setattr(pkl_mod.subprocess, "run", fake_run)
        return calls

    @pytest.mark.usefixtures("app")
    def test_evaluates_then_formats_with_the_pinned_tools(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls = self._record(monkeypatch, 0, 0, 0)
        assert pkl_mod.main(["generate"]) == 0
        assert calls == [self.EVAL, self.CHECK, self.FORMAT]

    @pytest.mark.usefixtures("app")
    @pytest.mark.parametrize("codes", [(3,), (0, 3), (0, 0, 3)])
    def test_stops_at_the_first_failure_and_returns_its_code(
        self, monkeypatch: pytest.MonkeyPatch, codes: tuple[int, ...]
    ) -> None:
        calls = self._record(monkeypatch, *codes)
        assert pkl_mod.main(["generate"]) == 3
        assert len(calls) == len(codes)

    def test_skips_ruff_when_no_python_is_generated(
        self, app: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for path in self.FILES:
            (app / path).unlink()
        calls = self._record(monkeypatch, 0)
        assert pkl_mod.main(["generate"]) == 0
        assert calls == [self.EVAL]

    def test_refuses_a_hook_it_would_not_run(
        self,
        app: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        (app / "contract" / "post-generate.sh").write_text("")
        calls = self._record(monkeypatch)
        assert pkl_mod.main(["generate"]) == 1
        assert calls == []
        assert "post-generate.sh" in capsys.readouterr().err

    def test_fails_outside_a_repo_root(
        self,
        app: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.chdir(app / "contract")
        calls = self._record(monkeypatch)
        assert pkl_mod.main(["generate"]) == 1
        assert calls == []
        assert "repo root" in capsys.readouterr().err

    @pytest.mark.usefixtures("app")
    def test_fails_before_writing_anything_without_uvx(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        calls = self._record(monkeypatch)
        with private_stdlib(pkl_mod, "shutil") as local_shutil:
            monkeypatch.setattr(local_shutil, "which", lambda name: None)
            assert pkl_mod.main(["generate"]) == 1
        assert calls == []
        assert "uvx not found" in capsys.readouterr().err
