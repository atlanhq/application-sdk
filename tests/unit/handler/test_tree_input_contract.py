"""``tree_input_contract``: which generated module the API host serves (FND-6070).

The contract toolkit also emits an importable ``generated/<ep_snake>/_input.py``
for a hyphenated bundle entry point. An app that keeps its own relocated
``<package>/<ep_snake>/_input.py`` must keep serving that copy.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest
from fastapi import HTTPException
from pydantic import BaseModel

from application_sdk.handler.metadata_routes import tree_input_contract


class _Relocated(BaseModel):
    hand_maintained: str = "x"


class _Generated(BaseModel):
    generated: str = "y"


def _module(name: str, contract: type[BaseModel]) -> types.ModuleType:
    module = types.ModuleType(name)
    module.AppInputContract = contract  # type: ignore[attr-defined]
    return module


@pytest.fixture
def generated_dir(tmp_path: Path) -> Path:
    (tmp_path / "bulk-export").mkdir()
    (tmp_path / "bulk-export" / "manifest.json").write_text("{}")
    return tmp_path


@pytest.fixture
def with_kebab_original(generated_dir: Path) -> Path:
    (generated_dir / "bulk-export" / "_input.py").write_text("")
    return generated_dir


def test_relocated_copy_wins_over_generated_package(
    generated_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "pkg.bulk_export._input", _module("r", _Relocated))
    monkeypatch.setitem(
        sys.modules, "pkg.generated.bulk_export._input", _module("g", _Generated)
    )
    assert tree_input_contract(generated_dir, "pkg", "bulk-export") is _Relocated


def test_generated_package_served_without_a_relocated_copy(
    with_kebab_original: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    generated_dir = with_kebab_original
    monkeypatch.setitem(sys.modules, "pkg.bulk_export._input", None)
    monkeypatch.setitem(
        sys.modules, "pkg.generated.bulk_export._input", _module("g", _Generated)
    )
    assert tree_input_contract(generated_dir, "pkg", "bulk-export") is _Generated


def test_neither_module_is_a_404(
    generated_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "pkg.bulk_export._input", None)
    monkeypatch.setitem(sys.modules, "pkg.generated.bulk_export._input", None)
    with pytest.raises(HTTPException) as exc:
        tree_input_contract(generated_dir, "pkg", "bulk-export")
    assert exc.value.status_code == 404


@pytest.mark.parametrize("kebab_original_kept", [True, False])
def test_generated_package_skipped_when_the_kebab_original_was_deleted(
    generated_dir: Path, monkeypatch: pytest.MonkeyPatch, kebab_original_kept: bool
) -> None:
    """An app whose post-generate hook deletes the kebab-case ``_input.py``
    opted out of the generated contract; the snake_case copy must not opt it
    back in. With the original kept, the copy is served."""
    if kebab_original_kept:
        (generated_dir / "bulk-export" / "_input.py").write_text("")
    monkeypatch.setitem(sys.modules, "pkg.bulk_export._input", None)
    monkeypatch.setitem(
        sys.modules, "pkg.generated.bulk_export._input", _module("g", _Generated)
    )
    if kebab_original_kept:
        assert tree_input_contract(generated_dir, "pkg", "bulk-export") is _Generated
    else:
        with pytest.raises(HTTPException) as exc:
            tree_input_contract(generated_dir, "pkg", "bulk-export")
        assert exc.value.status_code == 404
