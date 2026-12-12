"""``_redirect_temporary_path`` leaves no SDK module on the old staging root.

The redirect rebinds module attributes named exactly ``TEMPORARY_PATH``. A
module that binds the constant under another name (``import ... as
_TEMPORARY_PATH``) keeps writing to the old root, which is the contamination
the kit's ``temporary_path`` fixture exists to prevent. These tests scan every
loaded ``application_sdk`` module attribute, whatever its name.
"""

from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path

import pytest

from application_sdk import constants
from application_sdk.testing.fixtures import _redirect_temporary_path

# Imported so the scan covers the SqlApp modules, which bound the constant
# under an alias before this test existed.
_SQL_APP_MODULES = (
    "application_sdk.templates.sql_app",
    "application_sdk.templates._sql_app_entity",
)


def _stale_bindings(old: str) -> list[str]:
    """Every ``module.attr`` in ``application_sdk`` still equal to *old*."""
    stale: list[str] = []
    for name, module in list(sys.modules.items()):
        if not name.startswith("application_sdk") or module is None:
            continue
        if module is constants:
            continue
        # ``vars``, not ``getattr``: never trigger a PEP 562 deprecation alias.
        for attr, value in list(vars(module).items()):
            if isinstance(value, str) and value == old:
                stale.append(f"{name}.{attr}")
    return stale


def test_redirect_leaves_no_module_attribute_on_the_old_path(
    tmp_path: Path,
) -> None:
    for module in _SQL_APP_MODULES:
        importlib.import_module(module)
    old = constants.TEMPORARY_PATH
    target = os.path.join(str(tmp_path), "redirected") + os.sep

    with pytest.MonkeyPatch.context() as patcher:
        _redirect_temporary_path(patcher, target)
        assert constants.TEMPORARY_PATH == target
        assert _stale_bindings(old) == []


def test_sql_app_output_path_follows_the_redirect(
    tmp_path: Path,
) -> None:
    """``resolve_output_path`` reads the staging root when called."""
    from application_sdk.templates import _sql_app_entity
    from application_sdk.templates.contracts.sql_metadata import (
        ExtractionTaskInput,
    )

    target = os.path.join(str(tmp_path), "redirected") + os.sep
    with pytest.MonkeyPatch.context() as patcher:
        _redirect_temporary_path(patcher, target)
        patcher.setattr(
            _sql_app_entity, "build_output_path", lambda: "artifacts/apps/x/run"
        )
        resolved = _sql_app_entity._SqlEntityIOMixin.resolve_output_path(
            ExtractionTaskInput()
        )
    assert resolved == os.path.join(target, "artifacts/apps/x/run")
