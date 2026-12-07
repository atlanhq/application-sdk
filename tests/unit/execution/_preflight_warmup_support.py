"""Shared doubles and helpers for the preflight warmup tests.

Used by ``test_preflight_warmup.py`` and ``test_preflight_warmup_activities.py``.
"""

from __future__ import annotations

from typing import Any

from application_sdk.handler.contracts import (
    CheckTier,
)
from application_sdk.testing import WarmingSource, WarmingSourceHandler

_PREFLIGHT_ONLY = frozenset({CheckTier.PREFLIGHT})
_READY_WAIT = frozenset({CheckTier.WARMUP})


def _handler(*script: Any, **kwargs: Any) -> WarmingSourceHandler:
    return WarmingSourceHandler(WarmingSource(list(script)), **kwargs)
