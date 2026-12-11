"""Tests for the shared class registry in ``_ast_common._class_registry`` (FND-6177).

K006, K016 and the filter-string acceptance check each kept a copy of this
pass. It decides which classes those rules see, so it lives in one place.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from conformance.suite.checks._ast_common._class_registry import build_class_registry
from tests._helpers import write_py

_CHECKS_ROOT = Path(__file__).resolve().parents[1] / "conformance" / "suite" / "checks"

_APP = """\
from application_sdk.app import App, entrypoint
from .contracts import Out as Renamed

class In:
    url: str

class MyApp(App):
    @entrypoint
    async def extract(self, input: In) -> Renamed:
        pass
"""

_CONTRACTS = """\
class Out:
    field: str
"""


def test_keys_every_map_by_the_root_relative_path(tmp_path: Path) -> None:
    paths = write_py(tmp_path, {"app/main.py": _APP, "app/contracts.py": _CONTRACTS})

    registry = build_class_registry(paths, tmp_path)

    rels = {str(Path("app/main.py")), str(Path("app/contracts.py"))}
    assert set(registry.trees) == rels
    assert set(registry.directives) == rels
    assert set(registry.aliases) == rels
    assert registry.by_name["Out"].file == str(Path("app/contracts.py"))
    assert registry.aliases[str(Path("app/main.py"))]["Renamed"] == "Out"


def test_finds_the_entrypoint_and_de_aliases_its_contracts(tmp_path: Path) -> None:
    paths = write_py(tmp_path, {"app/main.py": _APP, "app/contracts.py": _CONTRACTS})

    (ep,) = build_class_registry(paths, tmp_path).code.entrypoints

    assert ep.wire_name == "extract"
    assert ep.input_class_name == "In"
    assert ep.output_class_name == "Out"


def test_first_definition_of_a_class_name_wins(tmp_path: Path) -> None:
    paths = write_py(
        tmp_path,
        {"a.py": "class Dup:\n    x: int\n", "b.py": "class Dup:\n    y: int\n"},
    )

    registry = build_class_registry(paths, tmp_path)

    assert registry.by_name["Dup"].file == "a.py"


def test_skips_a_file_that_does_not_parse(tmp_path: Path) -> None:
    paths = write_py(tmp_path, {"bad.py": "def (:\n", "ok.py": "class Ok: pass\n"})

    registry = build_class_registry(paths, tmp_path)

    assert set(registry.trees) == {"ok.py"}
    assert set(registry.by_name) == {"Ok"}


def test_reads_each_files_suppression_directives(tmp_path: Path) -> None:
    src = "class Out:  # conformance: ignore[K006] reason\n    x: int\n"
    paths = write_py(tmp_path, {"m.py": src})

    registry = build_class_registry(paths, tmp_path)

    assert 1 in registry.directives["m.py"]


@pytest.mark.parametrize(
    "module",
    [
        "manifest_contract/_check.py",
        "manifest_contract/_filter_string_acceptance.py",
        "artifact_schema_declared/_check.py",
    ],
)
def test_the_k_series_rules_build_no_registry_of_their_own(module: str) -> None:
    """Each calls the shared pass instead of walking classes or entrypoints itself."""
    tree = ast.parse((_CHECKS_ROOT / module).read_text(encoding="utf-8"))
    called = {
        node.func.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }

    assert "build_class_registry" in called
    assert called.isdisjoint({"collect_classes", "scan_file_for_entrypoint_contracts"})
