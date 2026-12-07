"""pytest fixtures shared by the lens test modules.

Each ``test_lens_<area>.py`` star-imports this module, so pytest collects these
fixtures per module. The autouse ones applied to every test of the single
module these were split from, and still apply to every test of each split
module; conftest.py would apply them to the whole CI script suite.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from _lens_support import (
    SRC_V1,
)
from reviewer_core import llm as llm_mod

__all__ = [
    "no_registered_secrets",
    "repo",
]


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "application_sdk" / "storage").mkdir(parents=True)
    (tmp_path / "application_sdk" / "storage" / "fetch.py").write_text(SRC_V1)
    (tmp_path / "tests" / "unit").mkdir(parents=True)
    (tmp_path / "tests" / "unit" / "test_fetch.py").write_text(
        "from application_sdk.storage.fetch import fetch\n\ndef test_fetch():\n    assert fetch\n"
    )
    cfg = tmp_path / ".github" / "lens"
    (cfg / "cards").mkdir(parents=True)
    (cfg / "cards" / "python-correctness.md").write_text(
        "# python-correctness\n- Flag: unchecked None.\n"
    )
    (cfg / "cards" / "security.md").write_text("# security\n- Flag: secrets in logs.\n")
    (cfg / "rules.toml").write_text(
        '[[path]]\nglob = "application_sdk/storage/**"\ncards = ["security", "python-correctness"]\n'
        '[[path]]\nglob = "**"\ncards = ["python-correctness"]\n'
    )
    return tmp_path


@pytest.fixture(autouse=True)
def no_registered_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test starts with no registered secret. The set is module-global,
    and a key one test registers (`api_key="k"`) would otherwise mask every
    `k` in a later test's error text."""
    monkeypatch.setattr(llm_mod, "_SECRETS", set())
