"""Shared contracts and autouse state reset for the App base tests.

Used by ``test_base.py``, ``test_base_workflow_class.py`` and
``test_base_interaction_relay.py``. Each imports ``_reset_app_base_state`` by
name so the autouse fixture applies to its tests.
"""

from __future__ import annotations

import pytest

from application_sdk.app.base import _app_state, _app_state_lock
from application_sdk.contracts.base import Input, Output
from application_sdk.execution._temporal.app_workflow import _workflow_class_cache


class _BLDXInput(Input, allow_unbounded_fields=True):
    """Pydantic-only (no @dataclass): keeps `_BLDXInput()` callable with defaults."""

    value: str = ""


class _BLDXOutput(Output, allow_unbounded_fields=True):
    result: str = ""


@pytest.fixture(autouse=True)
def _reset_app_base_state():
    with _app_state_lock:
        _app_state.clear()
    _workflow_class_cache.clear()
    yield
    with _app_state_lock:
        _app_state.clear()
    _workflow_class_cache.clear()
