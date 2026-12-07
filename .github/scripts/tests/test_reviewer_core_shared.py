"""lens and connector-reviewer share one engine (`reviewer_core`), not two copies.

The two reviewers once held 23 same-named modules, 8,905 lines of them the
same, with no shared import: every engine fix had to be ported by hand, and
some were not (FND-5640). The engine now lives in `.github/scripts/reviewer_core`.
These tests keep it there: a module copied back into a reviewer, or two
reviewer modules that drift into the same code again, fails here.
"""

from __future__ import annotations

import difflib
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
LENS = SCRIPTS / "lens"
CONNECTOR_REVIEWER = SCRIPTS / "connector_reviewer"
CORE = SCRIPTS / "reviewer_core"

#: At or above this difflib ratio, two namesake modules are one module kept
#: twice: move the shared part to `reviewer_core` and pass in what differs.
MAX_RATIO = 0.9


def _ratio(a: Path, b: Path) -> float:
    return difflib.SequenceMatcher(
        None,
        a.read_text(encoding="utf-8").splitlines(),
        b.read_text(encoding="utf-8").splitlines(),
        autojunk=False,
    ).ratio()


def _namesakes() -> list[str]:
    return sorted(
        p.name
        for p in LENS.glob("*.py")
        if (CONNECTOR_REVIEWER / p.name).is_file() and p.name != "__init__.py"
    )


def test_the_namesakes_are_found():
    """The parametrised test below needs modules to compare; a moved directory
    would otherwise pass it vacuously."""
    assert {"review.py", "agent.py", "tools.py"} <= set(_namesakes())


@pytest.mark.parametrize("name", _namesakes())
def test_no_lens_module_is_a_copy_of_its_connector_reviewer_namesake(name: str):
    ratio = _ratio(LENS / name, CONNECTOR_REVIEWER / name)
    assert ratio < MAX_RATIO, (
        f"lens/{name} and connector_reviewer/{name} are {ratio:.2f} similar: "
        "move what they share to reviewer_core and pass in what differs "
        "(.github/connector-reviewer/FORK.md)"
    )


def test_no_reviewer_keeps_a_module_the_engine_holds():
    """A module of `reviewer_core` copied back into a reviewer would be a fork
    of the engine again, even before it drifts."""
    engine = {p.name for p in CORE.glob("*.py")} - {"__init__.py"}
    for reviewer in (LENS, CONNECTOR_REVIEWER):
        kept = engine & {p.name for p in reviewer.glob("*.py")}
        # `identity.py` is each reviewer's own value of `reviewer_core.identity`.
        assert kept <= {"identity.py"}, (reviewer.name, sorted(kept))


def test_the_engine_names_no_reviewer():
    """Nothing in `reviewer_core` imports a reviewer: what differs is passed in
    (an `Identity`, a `Layout`, an `Approach`), so both reviewers' tests can
    run in one process."""
    for src in CORE.glob("*.py"):
        text = src.read_text(encoding="utf-8")
        for reviewer in ("lens", "connector_reviewer"):
            assert f"from {reviewer}" not in text, (src.name, reviewer)
            assert f"import {reviewer}" not in text, (src.name, reviewer)
