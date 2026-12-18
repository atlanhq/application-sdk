"""Tests for the sdr-e2e action's pytest plugin that raises the e2e poll budgets.

Run against the real harness base classes, so a rename of a budget attribute or
a base class fails here rather than silently turning the plugin into a no-op on
every connector.
"""

from __future__ import annotations

import importlib
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent.parent / "actions" / "sdr-e2e"))
budgets = importlib.import_module("e2e_ci_budgets")

from application_sdk.testing.e2e._base_types import (  # noqa: E402
    _derive_progress_stall_seconds,
)
from application_sdk.testing.e2e.base import BaseE2ETest  # noqa: E402

_ATTRIBUTES = ("ae_poll_timeout_seconds", "ae_stall_grace_seconds")


def _bases() -> list[type]:
    """Every base the plugin may change, so each can be put back."""
    found: list[type] = []
    for module, name in budgets._BASES:
        cls = budgets._load(module, name)
        if cls is not None:
            found.append(cls)
    return found


@pytest.fixture(autouse=True)
def _restore_bases() -> Iterator[None]:
    """Put every base class back exactly as it was, so no other test sees raised budgets."""
    saved = {
        cls: {name: cls.__dict__[name] for name in _ATTRIBUTES if name in cls.__dict__}
        for cls in _bases()
    }
    yield
    for cls, values in saved.items():
        for name in _ATTRIBUTES:
            if name in values:
                setattr(cls, name, values[name])
            elif name in cls.__dict__:
                delattr(cls, name)


def _only_e2e_base() -> tuple[tuple[str, str], ...]:
    return (("application_sdk.testing.e2e.base", "BaseE2ETest"),)


def test_raises_a_budget_below_the_target() -> None:
    """Set below the target explicitly, so the test does not depend on what the
    harness default happens to be (the fixture restores it afterwards)."""
    BaseE2ETest.ae_poll_timeout_seconds = 600
    BaseE2ETest.ae_stall_grace_seconds = 180

    changed = budgets.raise_budgets(_only_e2e_base())

    assert BaseE2ETest.ae_poll_timeout_seconds == budgets.AE_POLL_TIMEOUT_SECONDS
    assert BaseE2ETest.ae_stall_grace_seconds == budgets.AE_STALL_GRACE_SECONDS
    assert changed["BaseE2ETest.ae_poll_timeout_seconds"] == (
        600,
        budgets.AE_POLL_TIMEOUT_SECONDS,
    )
    assert changed["BaseE2ETest.ae_stall_grace_seconds"] == (
        180,
        budgets.AE_STALL_GRACE_SECONDS,
    )


def test_the_harness_default_is_never_left_below_the_target() -> None:
    """Whatever the installed harness defaults to, the result is at least the target."""
    budgets.raise_budgets(_only_e2e_base())

    assert BaseE2ETest.ae_poll_timeout_seconds >= budgets.AE_POLL_TIMEOUT_SECONDS
    assert BaseE2ETest.ae_stall_grace_seconds >= budgets.AE_STALL_GRACE_SECONDS


def test_the_derived_watchdog_rises_to_ten_minutes() -> None:
    """The watchdog is not pinned; it follows the raised ceiling."""
    BaseE2ETest.ae_poll_timeout_seconds = 600
    budgets.raise_budgets(_only_e2e_base())

    assert _derive_progress_stall_seconds(BaseE2ETest.ae_poll_timeout_seconds) == 600


def test_a_suite_that_sets_its_own_budget_keeps_it() -> None:
    class _PinnedSuite(BaseE2ETest):
        ae_poll_timeout_seconds = 400

    budgets.raise_budgets(_only_e2e_base())

    assert _PinnedSuite.ae_poll_timeout_seconds == 400


def test_a_suite_with_a_small_ceiling_and_no_pinned_watchdog_stays_valid() -> None:
    """Pinning the watchdog would break this suite; deriving it cannot."""

    class _SmallCeiling(BaseE2ETest):
        ae_poll_timeout_seconds = 400

    budgets.raise_budgets(_only_e2e_base())

    assert _SmallCeiling.dag_progress_stall_seconds is None
    assert _derive_progress_stall_seconds(400) < 400


def test_never_lowers_a_budget() -> None:
    BaseE2ETest.ae_poll_timeout_seconds = 3600

    changed = budgets.raise_budgets(_only_e2e_base())

    assert BaseE2ETest.ae_poll_timeout_seconds == 3600
    assert "BaseE2ETest.ae_poll_timeout_seconds" not in changed


def test_a_missing_harness_is_skipped() -> None:
    assert budgets.raise_budgets((("no_such_module.anywhere", "Nothing"),)) == {}


def test_a_class_without_the_attributes_is_skipped(tmp_path: Path) -> None:
    module = tmp_path / "plain_base_for_budgets.py"
    module.write_text("class Plain:\n    other = 1\n")
    sys.path.insert(0, str(tmp_path))
    try:
        changed = budgets.raise_budgets((("plain_base_for_budgets", "Plain"),))
    finally:
        sys.path.remove(str(tmp_path))

    assert changed == {}


def test_pytest_configure_raises_the_default_bases() -> None:
    budgets.pytest_configure(None)

    assert BaseE2ETest.ae_poll_timeout_seconds == budgets.AE_POLL_TIMEOUT_SECONDS


def test_the_action_loads_the_plugin() -> None:
    """The plugin does nothing unless the action's pytest step loads it."""
    action = (
        Path(__file__).parent.parent.parent / "actions" / "sdr-e2e" / "action.yaml"
    ).read_text()

    assert "-p e2e_ci_budgets" in action
    assert 'PYTHONPATH="$SDR_E2E_ROOT' in action
