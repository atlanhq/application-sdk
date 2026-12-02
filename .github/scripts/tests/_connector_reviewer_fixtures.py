"""pytest fixtures shared by the connector-reviewer test modules.

Each ``test_connector_reviewer_<area>.py`` star-imports this module, so pytest
collects these fixtures per module. The autouse ones applied to every test of
the single module these were split from, and still apply to every test of each
split module; conftest.py would apply them to the whole CI script suite.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from _connector_reviewer_support import (
    FLEET_DIR,
    FP01,
    FP02,
    SRC_V1,
)
from connector_reviewer import llm as llm_mod

__all__ = [
    "_fleet_principles_configured",
    "_own_runner_temp",
    "fleet_principles",
    "no_registered_secrets",
    "repo",
]


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "app" / "storage").mkdir(parents=True)
    (tmp_path / "app" / "storage" / "fetch.py").write_text(SRC_V1)
    (tmp_path / "tests" / "unit").mkdir(parents=True)
    (tmp_path / "tests" / "unit" / "test_fetch.py").write_text(
        "from app.storage.fetch import fetch\n\ndef test_fetch():\n    assert fetch\n"
    )
    fleet = tmp_path / FLEET_DIR
    fleet.mkdir()
    (fleet / "fp01-never-publish-undeclared-loss.md").write_text(FP01)
    (fleet / "fp02-never-log-a-credential.md").write_text(FP02)
    (fleet / "README.md").write_text("# Fleet principles\n\nNot a principle.\n")
    return tmp_path


@pytest.fixture(scope="session")
def fleet_principles(tmp_path_factory: pytest.TempPathFactory) -> Path:
    d = tmp_path_factory.mktemp("fleet-principles")
    (d / "fp01-never-publish-undeclared-loss.md").write_text(FP01)
    (d / "fp02-never-log-a-credential.md").write_text(FP02)
    return d


@pytest.fixture(autouse=True)
def _fleet_principles_configured(
    monkeypatch: pytest.MonkeyPatch, fleet_principles: Path
) -> None:
    """A review does not start without the fleet principles, so every CLI test
    would have to name a directory. They get a valid one from the environment;
    the tests about a missing directory take it away again."""
    monkeypatch.setenv("CONNECTOR_REVIEWER_PRINCIPLES_DIR", str(fleet_principles))


@pytest.fixture(autouse=True)
def no_registered_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test starts with no registered secret. The set is module-global,
    and a key one test registers (`api_key="k"`) would otherwise mask every
    `k` in a later test's error text."""
    monkeypatch.setattr(llm_mod, "_SECRETS", set())


@pytest.fixture(autouse=True)
def _own_runner_temp(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
):
    """Each test gets its own job temp directory, so no test sees a verdict
    another test (or the CI job running the suite) recorded."""
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path_factory.mktemp("runner")))
