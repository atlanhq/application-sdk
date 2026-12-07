"""``ExtractionOutput.success`` agrees with ``status`` unless set explicitly."""

from __future__ import annotations

import pytest

from application_sdk.contracts.base import OutputStatus
from application_sdk.templates.contracts.incremental_sql import (
    IncrementalExtractionOutput,
)
from application_sdk.templates.contracts.sql_metadata import ExtractionOutput


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({}, True),
        ({"status": OutputStatus.SUCCESS}, True),
        ({"status": OutputStatus.PARTIAL_SUCCESS}, True),
        ({"status": OutputStatus.FAILURE}, False),
        ({"error": "source unreachable"}, False),
    ],
)
def test_unset_success_is_derived(kwargs: dict[str, object], expected: bool) -> None:
    assert ExtractionOutput(**kwargs).success is expected


@pytest.mark.parametrize("explicit", [True, False])
def test_explicit_success_is_kept(explicit: bool) -> None:
    assert ExtractionOutput(success=explicit).success is explicit


def test_model_copy_keeps_derived_success() -> None:
    """``finalize_extraction`` returns ``base.model_copy(update=...)``, which
    does not re-run validators; the value stamped at construction survives."""
    base = ExtractionOutput()
    assert base.model_copy(update={"records_uploaded": 3}).success is True


def test_round_trip_through_serialization() -> None:
    """Temporal carries the output as JSON; the derived value must survive."""
    out = ExtractionOutput(status=OutputStatus.FAILURE)
    restored = ExtractionOutput.model_validate_json(out.model_dump_json())
    assert restored.success is False
    assert restored.status is OutputStatus.FAILURE


def test_subclass_inherits_derivation() -> None:
    assert IncrementalExtractionOutput().success is True
