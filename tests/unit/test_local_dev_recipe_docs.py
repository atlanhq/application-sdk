"""Author-facing guides and ``DaprNotDetectedError`` never send authors to ``poe start-deps``.

``start-deps`` is a task in the SDK's own ``pyproject.toml``: a fresh app project
does not have it. It would not help either: its ``export DAPR_HTTP_PORT=...``
lives in poe's child shell, so an app started afterwards in the author's shell
still raises ``DaprNotDetectedError``. Local dev has one recipe,
``run_dev_combined()``, and one production-like alternative, ``daprd`` run
directly (``docs/guides/getting-started.md``).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from application_sdk.main_errors import DaprNotDetectedError

_REPO_ROOT = Path(__file__).resolve().parents[2]
_FORBIDDEN = "start-deps"

# The released changelog records history and is not edited by hand.
_EXCLUDED_DIRS = (_REPO_ROOT / "docs" / "changelog",)


def _author_facing_markdown() -> list[Path]:
    files = [
        *(_REPO_ROOT / "docs").rglob("*.md"),
        *(_REPO_ROOT / "tools" / "migrate_v3").rglob("*.md"),
        _REPO_ROOT / "README.md",
    ]
    return sorted(
        f
        for f in files
        if f.is_file() and not any(f.is_relative_to(d) for d in _EXCLUDED_DIRS)
    )


def test_scan_covers_the_guides() -> None:
    """Guard the scan itself: an empty or misrooted glob would pass vacuously."""
    names = {p.relative_to(_REPO_ROOT).as_posix() for p in _author_facing_markdown()}
    assert "docs/guides/getting-started.md" in names
    assert "docs/upgrade-guide-v3.md" in names
    assert "tools/migrate_v3/MIGRATION_PROMPT.md" in names


@pytest.mark.parametrize(
    "path",
    _author_facing_markdown(),
    ids=lambda p: p.relative_to(_REPO_ROOT).as_posix(),
)
def test_guide_does_not_mention_start_deps(path: Path) -> None:
    lines = [
        f"{n}: {line.strip()}"
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if _FORBIDDEN in line
    ]
    assert not lines, (
        f"{path.relative_to(_REPO_ROOT)} mentions `{_FORBIDDEN}`, a task only the "
        "SDK repo has. Point authors at run_dev_combined() or the daprd recipe in "
        "docs/guides/getting-started.md instead:\n" + "\n".join(lines)
    )


def test_dapr_not_detected_error_names_a_recipe_authors_have() -> None:
    message = DaprNotDetectedError().message
    assert _FORBIDDEN not in message
    assert "run_dev_combined" in message
    assert "DAPR_HTTP_PORT" in message
