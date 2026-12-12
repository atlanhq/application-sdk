"""The docs check fails a YAML example that pins an action to a mutable ref (FND-6171)."""

from __future__ import annotations

from pathlib import Path

import check_docs_action_pins as check
import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]

# The steps docs/standards/unit-tests-gate.md's reference template had before
# FND-6171: three third-party actions on mutable tags.
PRE_FIX_TEMPLATE = """\
# Unit-Tests Gate

```yaml
jobs:
  unit-tests:
    steps:
      - uses: actions/checkout@v4

      - name: Set up Python
        uses: actions/setup-python@v4.9.1

      - name: Install uv
        uses: astral-sh/setup-uv@v5
```
"""

SHA = "3d3c42e5aac5ba805825da76410c181273ba90b1"


def _lines(text: str) -> list[int]:
    return [v.line for v in check.find_violations("page.md", text)]


def test_pre_fix_template_is_rejected_at_its_file_lines() -> None:
    assert _lines(PRE_FIX_TEMPLATE) == [7, 10, 13]


def test_sha_pinned_steps_pass() -> None:
    page = PRE_FIX_TEMPLATE.replace("@v4.9.1", f"@{SHA} # v7.1.0")
    page = page.replace("@v5", f"@{SHA} # v10.4.0").replace("@v4", f"@{SHA}")
    assert _lines(page) == []


@pytest.mark.parametrize(
    "uses",
    [
        "atlanhq/application-sdk/.github/workflows/checks-reusable.yaml@main",
        "./.github/actions/setup-deps",
        "docker://alpine:3.20",
        "${{ matrix.action }}@v1",
    ],
)
def test_c001_exemptions_hold_in_docs(uses: str) -> None:
    assert _lines(f"```yaml\n- uses: {uses}\n```\n") == []


def test_angle_bracket_placeholder_is_not_a_pin() -> None:
    page = "```yaml\n- uses: actions/checkout@<sha>   # consumer repo\n```\n"
    assert _lines(page) == []


def test_a_placeholder_line_does_not_hide_a_real_tag_pin() -> None:
    page = "```yml\n- uses: actions/checkout@<sha>\n- uses: actions/cache@v4\n```\n"
    assert _lines(page) == [3]


@pytest.mark.parametrize("tag", ["", "python", "bash", "text"])
def test_non_yaml_blocks_are_not_read(tag: str) -> None:
    assert _lines(f"```{tag}\n- uses: actions/checkout@v4\n```\n") == []


def test_indented_block_inside_admonition_is_read() -> None:
    page = "!!! note\n    ```yaml\n    - uses: actions/checkout@v4\n    ```\n"
    assert _lines(page) == [3]


def test_main_reports_and_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    good = tmp_path / "good.md"
    good.write_text(f"```yaml\n- uses: actions/checkout@{SHA}\n```\n")
    bad = tmp_path / "bad.md"
    bad.write_text(PRE_FIX_TEMPLATE)
    assert check.main([str(good)]) == 0
    assert check.main([str(good), str(bad)]) == 1
    out = capsys.readouterr().out
    assert f"{bad}:7: Action 'actions/checkout' is pinned to mutable ref 'v4'" in out
    assert "3 action(s) in doc examples" in out


def test_no_arguments_checks_tracked_docs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = tmp_path / "docs" / "guide.md"
    page.parent.mkdir()
    page.write_text(PRE_FIX_TEMPLATE)
    monkeypatch.setattr(check, "tracked_docs", lambda: [str(page)])
    assert check.main([]) == 1


def test_no_arguments_and_no_tracked_docs_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(check, "tracked_docs", lambda: [])
    assert check.main([]) == 1


def test_tracked_docs_lists_nested_pages_only_under_docs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(REPO_ROOT)
    tracked = check.tracked_docs()
    assert "docs/standards/unit-tests-gate.md" in tracked
    assert all(p.startswith("docs/") for p in tracked)


def test_repository_docs_are_clean(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(REPO_ROOT)
    assert check.main([]) == 0
