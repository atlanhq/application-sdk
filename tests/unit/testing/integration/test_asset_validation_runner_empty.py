"""Runner asset validation when the transformed path yields no assets (FND-6163).

An empty :class:`AssetValidationReport` is ``ok``, so before this fix a missing
or empty transformed path logged "Asset validation passed: 0/0" and returned,
even in strict mode. These tests pin that a zero-asset run fails in strict mode
and warns (naming the path) otherwise.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from pyatlan_v9.model.assets import Database

from application_sdk.testing.integration import runner as runner_module
from application_sdk.testing.integration.assertions import equals
from application_sdk.testing.integration.models import Scenario
from application_sdk.testing.integration.runner import BaseIntegrationTest

CONN = "default/snow/123"
WORKFLOW_ID = "wf-1"
RUN_ID = "run-1"
_RESPONSE = {"data": {"workflow_id": WORKFLOW_ID, "run_id": RUN_ID}}


def _scenario(**overrides) -> Scenario:
    return Scenario(
        name="wf",
        api="workflow",
        assert_that={"success": equals(True)},
        **overrides,
    )


def _transformed(base: Path) -> Path:
    return base / WORKFLOW_ID / RUN_ID / "transformed"


class _StrictSuite(BaseIntegrationTest):
    asset_validation_strict = True


def _layout_missing(base: Path) -> None:
    """Nothing written at all: the transformed path does not exist."""


def _layout_empty(base: Path) -> None:
    _transformed(base).mkdir(parents=True)


def _layout_parquet_only(base: Path) -> None:
    out = _transformed(base) / "Database"
    out.mkdir(parents=True)
    (out / "chunk-0.parquet").write_bytes(b"PAR1")


def _layout_wrong_subdirectory(base: Path) -> None:
    # Valid assets, but under a subdirectory other than output_subdirectory.
    out = base / WORKFLOW_ID / RUN_ID / "elsewhere" / "Database"
    out.mkdir(parents=True)
    db = Database.creator(name="DB", connection_qualified_name=CONN)
    (out / "entities.json").write_bytes(db.to_nested_bytes() + b"\n")


_EMPTY_LAYOUTS = pytest.mark.parametrize(
    "layout",
    [
        _layout_missing,
        _layout_empty,
        _layout_parquet_only,
        _layout_wrong_subdirectory,
    ],
    ids=["missing", "empty", "parquet-only", "wrong-subdirectory"],
)


class TestRunnerAssetValidationNoAssets:
    @_EMPTY_LAYOUTS
    def test_strict_class_attr_raises(self, tmp_path: Path, layout) -> None:
        layout(tmp_path)
        with pytest.raises(AssertionError, match="no transformed assets") as exc:
            _StrictSuite()._validate_assets(_scenario(), _RESPONSE, str(tmp_path))
        assert str(_transformed(tmp_path)) in str(exc.value)

    @_EMPTY_LAYOUTS
    def test_strict_scenario_override_raises(self, tmp_path: Path, layout) -> None:
        layout(tmp_path)
        with pytest.raises(AssertionError, match="no transformed assets"):
            BaseIntegrationTest()._validate_assets(
                _scenario(asset_validation_strict=True), _RESPONSE, str(tmp_path)
            )

    @_EMPTY_LAYOUTS
    def test_warn_first_warns_and_does_not_report_pass(
        self, tmp_path: Path, layout
    ) -> None:
        layout(tmp_path)
        with patch.object(runner_module, "logger") as logger:
            BaseIntegrationTest()._validate_assets(
                _scenario(), _RESPONSE, str(tmp_path)
            )
        logger.warning.assert_called_once()
        warned = logger.warning.call_args.args[-1]
        assert "no transformed assets" in warned
        assert str(_transformed(tmp_path)) in warned
        passed_logs = [
            c for c in logger.info.call_args_list if "passed" in str(c.args[0])
        ]
        assert passed_logs == []

    def test_scenario_non_strict_overrides_strict_class(self, tmp_path: Path) -> None:
        _layout_missing(tmp_path)
        with patch.object(runner_module, "logger") as logger:
            _StrictSuite()._validate_assets(
                _scenario(asset_validation_strict=False), _RESPONSE, str(tmp_path)
            )
        logger.warning.assert_called_once()

    def test_custom_output_subdirectory_is_named(self, tmp_path: Path) -> None:
        with pytest.raises(AssertionError, match="output_subdirectory='custom'"):
            _StrictSuite()._validate_assets(
                _scenario(output_subdirectory="custom"), _RESPONSE, str(tmp_path)
            )
