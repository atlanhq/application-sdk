"""E004/E007: an app-defined durable failure record before a per-item skip."""

from __future__ import annotations

import pytest

from conformance.suite.checks.error_handling import scan_text
from tests._helpers import ids


def _findings(src: str) -> list[str]:
    return ids(scan_text(src, "fake.py"))


_FAILURE_RECORD_SKIP = """\
async def parse_one(file_id):
    try:
        return await parse(file_id)
    except Exception as e:
        {record}
        return None
"""


@pytest.mark.parametrize(
    "record",
    [
        "await write_failure(failures_dir, file_id, _make_failure_record(file_id, e))",
        "record_failure(output_path, file_id, error=e)",
        "self._residuals.store_residual(file_id, e)",
    ],
)
def test_e004_e007_no_finding_after_a_durable_failure_record(record: str) -> None:
    found = _findings(_FAILURE_RECORD_SKIP.format(record=record))
    assert "E004" not in found
    assert "E007" not in found


_E004_RECORD_SKIP_WITH_PREFIX = """\
async def consume(item_id):
    try:
        return await fetch(item_id)
    except Exception as error:
        remember_context(error, item_id)
        {record}
        return None
"""


def test_e004_no_finding_when_a_durable_record_follows_a_helper_call() -> None:
    src = _E004_RECORD_SKIP_WITH_PREFIX.format(
        record="await write_failure(failure_path, item_id, build_failure_record(item_id, error))"
    )
    assert "E004" not in _findings(src)


@pytest.mark.parametrize(
    "record",
    [
        "remember_context(error, item_id)",
        "await write_failure(failure_path, item_id, build_failure_record(item_id))",
    ],
)
def test_e004_still_fires_when_the_record_after_a_helper_call_is_unproven(
    record: str,
) -> None:
    src = _E004_RECORD_SKIP_WITH_PREFIX.format(record=record)
    assert "E004" in _findings(src)


@pytest.mark.parametrize(
    "steps",
    [
        ("normalize(record)", "write_failure(path, record)"),
        ("normalize(payload=record)", "write_failure(path, record)"),
        ("normalize(error, record)", "write_failure(path, record)"),
        ("record.pop('message', error)", "write_failure(path, record)"),
        # the alias is the same object
        ("alias = record", "normalize(alias)", "write_failure(path, record)"),
    ],
)
def test_e004_still_fires_when_a_helper_may_have_stripped_the_record(
    steps: tuple[str, ...],
) -> None:
    body = "\n        ".join(("record = {'message': str(error)}", *steps))
    assert "E004" in _findings(_E004_RECORD_SKIP_WITH_PREFIX.format(record=body))


@pytest.mark.parametrize(
    "steps",
    [
        # no helper touches the record
        ("write_failure(path, record)",),
        # the writer reads the exception itself
        ("normalize(record)", "write_failure(path, record, error)"),
        # rebuilt from the exception after the helper
        (
            "normalize(record)",
            "record = {'message': str(error)}",
            "write_failure(path, record)",
        ),
    ],
)
def test_e004_no_finding_when_the_record_is_still_proven_after_a_helper(
    steps: tuple[str, ...],
) -> None:
    body = "\n        ".join(("record = {'message': str(error)}", *steps))
    assert "E004" not in _findings(_E004_RECORD_SKIP_WITH_PREFIX.format(record=body))


@pytest.mark.parametrize(
    "record",
    [
        # the record never sees the exception
        "await write_failure(failures_dir, file_id, {})",
        # not named as a failure record
        "metrics.record(file_id, e)",
        "cache.store(file_id, e)",
    ],
)
def test_e004_e007_still_fire_when_the_record_is_not_proven(record: str) -> None:
    found = _findings(_FAILURE_RECORD_SKIP.format(record=record))
    assert "E004" in found
    assert "E007" in found


def test_e004_e007_still_fire_on_an_empty_aggregate_after_a_failure_record() -> None:
    # Only a per-item None is the residual shape; `{}` reads as an empty result.
    found = _findings(
        _FAILURE_RECORD_SKIP.format(
            record="record_failure(output_path, file_id, e)"
        ).replace("return None", "return {}")
    )
    assert "E004" in found
    assert "E007" in found
