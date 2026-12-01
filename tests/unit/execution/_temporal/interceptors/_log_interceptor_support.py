"""Shared helpers for the LogInterceptor tests.

Used by ``test_log_interceptor.py`` and its sibling
``test_log_interceptor_*.py`` modules.
"""

from __future__ import annotations

from datetime import timedelta

from temporalio.converter import default as default_converter

from tests.unit._doubles import (
    WORKFLOW_START,
)

# ---------------------------------------------------------------------------
# Shared mock dataclasses
# ---------------------------------------------------------------------------


_NOW = WORKFLOW_START + timedelta(seconds=1.5)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _encode_header(value: str):
    """Encode a string as a Temporal payload for use in headers."""
    return default_converter().payload_converter.to_payload(value)
