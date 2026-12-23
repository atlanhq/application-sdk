"""The artifact report keeps a bounded sample of failures and counts the rest.

The field-map scan runs in the worker, so a drift that fails every record used to
hold one failure object per failing field per record until the activity ended.
The report now keeps ``_RETAINED_FAILURES`` samples and counts every later failure
by kind.

Two claims are asserted against the real validators:

* **Nothing a reader sees changes.** The counts, the rendered report and the
  telemetry matrix equal those of the same scan with the cap lifted.
* **Memory stays bounded.** ``tracemalloc`` peak over a 50k-record, all-failing
  scan stays far below what one object per failure would hold.
"""

from __future__ import annotations

import sys
import tracemalloc
from pathlib import Path

import msgspec
import pytest

from application_sdk.validation import artifacts as artifacts_module
from application_sdk.validation.artifacts import (
    FORMAT_NDJSON,
    FORMAT_PARQUET,
    OUTCOME_FLAGGED,
    ArtifactValidationFailure,
    ArtifactValidationReport,
    DeclaredField,
    FieldMapDeclaration,
    artifact_validation_matrix_json,
)
from application_sdk.validation.ndjson import NdjsonValidator

_CAP = artifacts_module._RETAINED_FAILURES
_RECORDS = 50_000
_UNDECODABLE_EVERY = 1_000

_NDJSON_DECLARATION = FieldMapDeclaration(
    fields=(
        # Declared upper-case, written lower-case: the re-cased column drift that
        # fails every record.
        DeclaredField(path="QUERY_ID", type="string"),
        DeclaredField(path="ROWS", type="int"),
    ),
    artifact_format=FORMAT_NDJSON,
)


def _write_all_failing(path: Path) -> Path:
    """Write ``_RECORDS`` lines: every record misses QUERY_ID and mistypes ROWS,
    and every ``_UNDECODABLE_EVERY``-th line is not JSON at all."""
    lines = []
    for i in range(_RECORDS):
        if i % _UNDECODABLE_EVERY == 0:
            lines.append(b"{not json")
        else:
            lines.append(msgspec.json.encode({"query_id": f"q{i}", "ROWS": "many"}))
    path.write_bytes(b"\n".join(lines))
    return path


def _uncapped(monkeypatch: pytest.MonkeyPatch) -> None:
    """Lift the sample cap, so the report keeps every failure as before."""
    monkeypatch.setattr(artifacts_module, "_RETAINED_FAILURES", sys.maxsize)


class TestNdjsonAllFailing:
    def test_samples_are_capped_and_every_count_is_unchanged(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        artifact = _write_all_failing(tmp_path / "out.json")
        undecodable = _RECORDS // _UNDECODABLE_EVERY
        decodable = _RECORDS - undecodable

        report = NdjsonValidator().validate(artifact, _NDJSON_DECLARATION)

        assert len(report.failures) == _CAP
        assert report.outcome == OUTCOME_FLAGGED
        assert report.total == _RECORDS
        assert report.passed == 0
        assert report.failed == _RECORDS
        assert report.undecodable == undecodable
        assert report.failure_count == undecodable + 2 * decodable
        assert report.failure_counts == {
            "undecodable": undecodable,
            "missing": decodable,
            "type_mismatch": decodable,
        }

        with monkeypatch.context() as m:
            _uncapped(m)
            full = NdjsonValidator().validate(artifact, _NDJSON_DECLARATION)
        assert len(full.failures) == full.failure_count == report.failure_count

        # What a reader sees is the same as when every failure was kept.
        assert report.format_report() == full.format_report()
        assert artifact_validation_matrix_json(
            report
        ) == artifact_validation_matrix_json(full)
        assert report.failures == full.failures[:_CAP]
        assert report.undecodable == full.undecodable
        assert report.ok is full.ok is False

    def test_the_overflow_line_counts_failures_that_were_only_counted(
        self, tmp_path: Path
    ) -> None:
        artifact = _write_all_failing(tmp_path / "out.json")
        report = NdjsonValidator().validate(artifact, _NDJSON_DECLARATION)

        shown = report.failures[:_CAP]
        tail = [line for line in report.format_report().splitlines() if "more" in line]
        expected = []
        for kind, total in sorted(report.failure_counts.items()):
            rest = total - sum(1 for f in shown if f.kind == kind)
            if rest:
                expected.append(f"  ... and {rest} more {kind}")
        assert tail == expected
        assert sum(int(line.split()[2]) for line in tail) == (
            report.failure_count - _CAP
        )

    def test_peak_memory_stays_bounded(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        artifact = _write_all_failing(tmp_path / "out.json")

        def peak() -> int:
            tracemalloc.start()
            try:
                NdjsonValidator().validate(artifact, _NDJSON_DECLARATION)
                return tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()

        bounded = peak()
        with monkeypatch.context() as m:
            _uncapped(m)
            unbounded = peak()

        # Measured: ~99k retained failures peak near 30 MB; the capped scan, 25
        # samples plus one record at a time, peaks near 150 KB.
        assert bounded < 1024 * 1024, bounded
        assert bounded * 20 < unbounded, (bounded, unbounded)


class TestParquetAllFailing:
    def test_corrupt_parts_are_counted_past_the_cap(self, tmp_path: Path) -> None:
        pa = pytest.importorskip("pyarrow")
        pq = pytest.importorskip("pyarrow.parquet")
        from application_sdk.validation.parquet import (
            ParquetFooterValidator,
        )

        parts = tmp_path / "parts"
        parts.mkdir()
        schema = pa.schema([pa.field("QUERY_ID", pa.string())])
        pq.write_table(
            pa.table({"QUERY_ID": pa.array([], pa.string())}, schema=schema),
            parts / "chunk-000.parquet",
        )
        corrupt = 40
        for i in range(1, corrupt + 1):
            (parts / f"chunk-{i:03d}.parquet").write_bytes(b"not a parquet file")
        declaration = FieldMapDeclaration(
            fields=(
                DeclaredField(path="QUERY_ID", type="string"),
                DeclaredField(path="START_TIME", type="timestamp"),
            ),
            artifact_format=FORMAT_PARQUET,
        )

        report = ParquetFooterValidator().validate(parts, declaration)

        assert len(report.failures) == _CAP
        assert report.total == 2 * (corrupt + 1)
        # The readable part misses START_TIME; each corrupt part fails both columns.
        assert report.failure_counts == {"missing": 1, "undecodable": 2 * corrupt}
        assert report.failed == report.failure_count == 2 * corrupt + 1
        assert report.passed == 1
        assert report.undecodable == 2 * corrupt


class TestReportCounts:
    @staticmethod
    def _failure(kind: str = "missing") -> ArtifactValidationFailure:
        return ArtifactValidationFailure(kind=kind, field="F")  # type: ignore[arg-type]

    def test_a_report_built_from_a_list_counts_every_entry(self) -> None:
        report = ArtifactValidationReport(
            failures=[self._failure() for _ in range(_CAP + 5)]
        )
        assert report.failure_count == _CAP + 5
        assert report.failure_counts == {"missing": _CAP + 5}

    def test_direct_appends_and_add_failure_are_both_counted(self) -> None:
        report = ArtifactValidationReport()
        for _ in range(_CAP):
            report.add_failure(self._failure())
        report.add_failure(self._failure("undecodable"))
        report.failures.append(self._failure("type_mismatch"))

        assert report.dropped_failures == {"undecodable": 1}
        assert report.failure_count == _CAP + 2
        assert report.undecodable == 1
        assert report.failure_counts == {
            "missing": _CAP,
            "undecodable": 1,
            "type_mismatch": 1,
        }

    def test_max_items_above_the_cap_lists_the_samples_and_counts_the_rest(
        self,
    ) -> None:
        report = ArtifactValidationReport(artifact_format=FORMAT_NDJSON, total=1)
        for _ in range(_CAP + 10):
            report.add_failure(self._failure())

        text = report.format_report(max_items=_CAP + 100)

        assert text.count("MISSING F") == _CAP
        assert text.endswith("  ... and 10 more missing")

    def test_only_dropped_failures_still_fail_the_report(self) -> None:
        report = ArtifactValidationReport(dropped_failures={"missing": 3})
        assert not report.ok
        assert report.outcome == OUTCOME_FLAGGED
        assert report.format_report(max_items=0).endswith("  ... and 3 more missing")

    def test_earlier_fields_keep_their_positional_slots(self) -> None:
        # The report is an exported, non-keyword-only dataclass, so a caller may
        # build it positionally. The new field must not shift any earlier one.
        report = ArtifactValidationReport(
            FORMAT_NDJSON, "contract", "record", 2, 3, 3, [], True, False, "why"
        )
        assert report.boundary is True
        assert report.validator_broken is False
        assert report.reason == "why"
        assert report.dropped_failures == {}
        assert report.ok


# ---------------------------------------------------------------------------
# The asset cell (FND-6146): NDJSON x ModelSource, reached through the wrapper
# ---------------------------------------------------------------------------

_ASSET_CONN = "default/snow/123"
_ASSET_RECORDS = 3_000


def _write_all_failing_assets(base: Path) -> Path:
    """Write ``_ASSET_RECORDS`` asset lines failing on every axis in turn.

    A third are not JSON (undecodable), a third are Tables with no
    ``qualifiedName`` (invalid), and a third are valid Tables each under its own
    un-emitted schema (one orphan per record). The invalid Tables all point at
    the one un-emitted schema ``S``, which is one orphan more.
    """
    from pyatlan_v9.model.assets import Table

    invalid = Table.creator(name="T", schema_qualified_name=f"{_ASSET_CONN}/DB/S")
    invalid.qualified_name = None
    invalid_line = invalid.to_nested_bytes()
    lines = []
    for i in range(_ASSET_RECORDS):
        if i % 3 == 0:
            lines.append(b"{not json")
        elif i % 3 == 1:
            lines.append(invalid_line)
        else:
            lines.append(
                Table.creator(
                    name=f"T{i}", schema_qualified_name=f"{_ASSET_CONN}/DB/S{i}"
                ).to_nested_bytes()
            )
    out = base / "transformed" / "Table"
    out.mkdir(parents=True, exist_ok=True)
    (out / "entities.json").write_bytes(b"\n".join(lines) + b"\n")
    return base / "transformed"


def _ndjson_cell(tmp_path: Path) -> tuple[ArtifactValidationReport, int]:
    artifact = _write_all_failing(tmp_path / "out.json")
    undecodable = _RECORDS // _UNDECODABLE_EVERY
    report = NdjsonValidator().validate(artifact, _NDJSON_DECLARATION)
    return report, undecodable + 2 * (_RECORDS - undecodable)


def _asset_cell(tmp_path: Path) -> tuple[ArtifactValidationReport, int]:
    from pyatlan_v9.model.assets import Asset

    from application_sdk.validation import ModelSource, validate_artifact

    target = _write_all_failing_assets(tmp_path)
    report = validate_artifact(target, ModelSource(model=Asset))
    return report, _ASSET_RECORDS + 1


@pytest.mark.parametrize("cell", [_ndjson_cell, _asset_cell], ids=["ndjson", "asset"])
def test_every_cell_keeps_a_bounded_sample_and_counts_every_failure(
    tmp_path: Path, cell
) -> None:
    from application_sdk.constants import ARTIFACT_VALIDATION_MAX_ITEMS_PER_AXIS

    report, expected = cell(tmp_path)

    assert len(report.failures) <= ARTIFACT_VALIDATION_MAX_ITEMS_PER_AXIS
    assert report.failure_count == expected
    assert report.outcome == OUTCOME_FLAGGED


class TestAssetCellAllFailing:
    @staticmethod
    def _scan(target: Path):
        from pyatlan_v9.model.assets import Asset

        from application_sdk.validation import ModelSource, validate_artifact

        return validate_artifact(target, ModelSource(model=Asset))

    def test_both_vocabularies_are_capped_and_every_count_is_unchanged(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from application_sdk.validation.assets import (
            AssetArtifactReport,
            asset_validation_event_fields,
        )

        target = _write_all_failing_assets(tmp_path)
        third = _ASSET_RECORDS // 3

        report = self._scan(target)

        assert isinstance(report, AssetArtifactReport)
        assets = report.assets
        assert len(report.failures) == _CAP
        assert len(assets.failures) == _CAP
        assert len(assets.orphans) == _CAP
        assert report.failure_counts == {
            "undecodable": third,
            "invalid": third,
            "missing": third + 1,
        }
        assert assets.failed == 2 * third
        assert assets.undeserializable == third
        assert assets.orphan_count == third + 1
        assert report.undecodable == assets.undeserializable

        with monkeypatch.context() as m:
            _uncapped(m)
            full = self._scan(target)
        assert len(full.failures) == full.failure_count == report.failure_count
        assert len(full.assets.failures) == full.assets.failed == assets.failed
        assert len(full.assets.orphans) == assets.orphan_count

        # What a reader sees is the same as when every failure was kept: both
        # rendered reports, the shared matrix, and the shipped asset event —
        # including its complete per-rule summary.
        assert report.format_report() == full.format_report()
        assert assets.format_report() == full.assets.format_report()
        assert artifact_validation_matrix_json(
            report
        ) == artifact_validation_matrix_json(full)
        assert asset_validation_event_fields(
            assets, app_name="app"
        ) == asset_validation_event_fields(full.assets, app_name="app")
        assert report.failures == full.failures[:_CAP]
        assert assets.failures == full.assets.failures[:_CAP]
        assert assets.orphans == full.assets.orphans[:_CAP]

    def test_the_pickled_report_does_not_grow_with_failing_records(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import pickle

        target = _write_all_failing_assets(tmp_path)
        bounded = len(pickle.dumps(self._scan(target)))
        with monkeypatch.context() as m:
            _uncapped(m)
            unbounded = len(pickle.dumps(self._scan(target)))

        # This report is what the interceptor's model arm pickles back from its
        # isolated child into the worker. Measured: ~20 KB capped against ~1 MB
        # with every failure kept.
        assert bounded < 64 * 1024, bounded
        assert bounded * 20 < unbounded, (bounded, unbounded)
