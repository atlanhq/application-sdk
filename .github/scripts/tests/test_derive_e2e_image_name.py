"""Is the e2e image always named after the repo that builds it?

The invariant is the install guard's: ``e2e_tenant_app.py install`` reads a repo
off a ``ghcr.io`` image name and refuses to publish when it differs from
``--repo-url`` (``github.repository``). The template repo passed its placeholder
app's name as ``app-image-name`` and failed every install at publish (FND-6109).

So the main test here feeds the derived image through the guard's own parser and
asserts it agrees with the repo url, for any ``app-image-name`` a caller passes.
"""

from __future__ import annotations

from pathlib import Path

import e2e_tenant_app as app
import pytest
from derive_e2e_image_name import (
    ignored_name_warning,
    image_repository,
    main,
)

_TEMPLATE = "atlanhq/atlan-app-template"


def _repo_url(repository: str) -> str:
    # What e2e-tests-reusable.yaml passes as --repo-url.
    return f"https://github.com/{repository}"


class TestTheGuardAgrees:
    def test_the_template_case_fails_the_guard_on_the_old_naming(self) -> None:
        # Red: the old naming, ghcr.io/atlanhq/<app-image-name>.
        old_image = "ghcr.io/atlanhq/atlan-your-app:sdr-test-1234abcd"
        assert app._normalize_repo_url(
            app._repo_from_image(old_image)
        ) != app._normalize_repo_url(_repo_url(_TEMPLATE))

    @pytest.mark.parametrize(
        "repository",
        [
            _TEMPLATE,
            "atlanhq/atlan-mysql-app",
            "atlanhq/atlan-openapi-app",
            "AtlanHQ/Atlan-Mixed-Case-App",
        ],
    )
    def test_the_derived_image_implies_the_repo_url(self, repository: str) -> None:
        # Green: the new naming agrees with --repo-url whatever the caller passed.
        image = f"{image_repository(repository)}:sdr-test-1234abcd"
        assert app._is_ghcr_image(image)
        assert app._normalize_repo_url(
            app._repo_from_image(image)
        ) == app._normalize_repo_url(_repo_url(repository))


class TestNaming:
    def test_it_is_ghcr_owner_and_repo(self) -> None:
        assert image_repository(_TEMPLATE) == "ghcr.io/atlanhq/atlan-app-template"

    def test_it_is_lowercased_for_ghcr(self) -> None:
        assert image_repository("AtlanHQ/Atlan-X-App") == "ghcr.io/atlanhq/atlan-x-app"

    def test_surrounding_whitespace_is_ignored(self) -> None:
        assert image_repository(f"  {_TEMPLATE}\n") == (
            "ghcr.io/atlanhq/atlan-app-template"
        )

    @pytest.mark.parametrize(
        "bad",
        [
            "",
            "atlan-app-template",
            "atlanhq/",
            "/atlan-app-template",
            "atlanhq/a/b",
            "atlanhq/a b",
            "atlanhq/a;rm -rf",
            "atlanhq/$(id)",
        ],
    )
    def test_anything_but_owner_slash_name_is_refused(self, bad: str) -> None:
        with pytest.raises(ValueError, match="owner/name"):
            image_repository(bad)


class TestTheDeprecatedInput:
    @pytest.mark.parametrize(
        "requested", ["", "  ", "atlan-app-template", "ATLAN-APP-TEMPLATE"]
    )
    def test_no_warning_when_absent_or_equal(self, requested: str) -> None:
        assert ignored_name_warning(_TEMPLATE, requested) == ""

    def test_a_different_name_warns_and_names_the_image_used(self) -> None:
        warning = ignored_name_warning(_TEMPLATE, "atlan-your-app")
        assert "'atlan-your-app' is ignored" in warning
        assert "ghcr.io/atlanhq/atlan-app-template" in warning

    def test_the_input_never_changes_the_name(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        names: set[str] = set()
        for i, requested in enumerate(
            ["", "atlan-your-app", "atlan-app-template", "other"]
        ):
            out = tmp_path / f"out-{i}"
            monkeypatch.setenv("GITHUB_OUTPUT", str(out))
            assert main(["--repository", _TEMPLATE, "--requested", requested]) == 0
            names.add(out.read_text(encoding="utf-8"))
        assert names == {"repository=ghcr.io/atlanhq/atlan-app-template\n"}


class TestCli:
    """``main`` exactly as build-app-image calls it: no output flag, the step's
    ``$GITHUB_OUTPUT`` in the environment."""

    def test_it_appends_the_output_to_github_output_and_prints_the_warning(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        out = tmp_path / "github_output"
        out.write_text("earlier=1\n", encoding="utf-8")
        monkeypatch.setenv("GITHUB_OUTPUT", str(out))
        rc = main(["--repository", _TEMPLATE, "--requested", "atlan-your-app"])
        assert rc == 0
        assert out.read_text(encoding="utf-8") == (
            "earlier=1\nrepository=ghcr.io/atlanhq/atlan-app-template\n"
        )
        stdout = capsys.readouterr().out
        assert stdout.startswith("::warning title=app-image-name ignored::")

    def test_without_github_output_it_prints_the_output(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
        assert main(["--repository", _TEMPLATE]) == 0
        assert "repository=ghcr.io/atlanhq/atlan-app-template\n" in (
            capsys.readouterr().out
        )

    def test_no_warning_line_for_a_matching_name(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "o"))
        main(["--repository", _TEMPLATE, "--requested", "atlan-app-template"])
        assert "::warning" not in capsys.readouterr().out

    def test_a_bad_repository_fails_loudly_and_sets_nothing(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        out = tmp_path / "o"
        monkeypatch.setenv("GITHUB_OUTPUT", str(out))
        rc = main(["--repository", "nope"])
        assert rc == 1
        assert "::error::" in capsys.readouterr().err
        assert not out.exists()
