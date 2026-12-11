"""F016 owes each scenario once per distinct input contract, not per @entrypoint.

A scenario drives the handler with one input contract, so a registration for
one entrypoint proves it for every entrypoint that takes the same contract.
Grouping fails closed: an entrypoint whose contract does not resolve stands
alone and owes the full matrix. Each case pairs a shape that groups with the
nearest one that must not.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from conformance.preflight_scenarios import SCENARIOS
from conformance.suite.checks.preflight import discover
from conformance.suite.checks.preflight._common import build_registry
from conformance.suite.checks.preflight._contract_groups import (
    ContractGroup,
    contract_groups,
)
from conformance.suite.checks.preflight._scenarios import scan
from conformance.suite.schema.findings import Finding

PRELUDE = (
    "import pytest\n"
    "from conformance.preflight_testing import assert_preflight_result\n\n"
)
ASSERT = (
    "    assert_preflight_result(result, required_checks=set(), "
    "observed_checks=set(), expected_status='ready')\n"
)
HANDLER = (
    "from application_sdk.handler import Handler\n"
    "class H(Handler):\n"
    "    async def preflight_check(self, input): ...\n"
)

SHARED_IN_FILE = (
    "from application_sdk.app import App, entrypoint\n"
    "from pydantic import BaseModel\n"
    "class ExtractInput(BaseModel): pass\n"
    "class C(App):\n"
    "    @entrypoint\n"
    "    async def extract_metadata(self, input: ExtractInput): pass\n"
    "    @entrypoint\n"
    "    async def extract_lineage(self, input: ExtractInput): pass\n"
)

DISTINCT = (
    "from application_sdk.app import App, entrypoint\n"
    "from pydantic import BaseModel\n"
    "class MetadataInput(BaseModel): pass\n"
    "class LineageInput(BaseModel): pass\n"
    "class C(App):\n"
    "    @entrypoint\n"
    "    async def extract_metadata(self, input: MetadataInput): pass\n"
    "    @entrypoint\n"
    "    async def extract_lineage(self, input: LineageInput): pass\n"
)


@pytest.fixture(autouse=True)
def _one_scenario(monkeypatch: pytest.MonkeyPatch) -> None:
    """Narrow the matrix to two app-owned scenarios."""
    monkeypatch.setitem(SCENARIOS, "F016", ("healthy", "mandatory_failure"))


def _write(tmp_path: Path, files: dict[str, str]) -> None:
    for rel, body in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)


def _app(tmp_path: Path, files: dict[str, str]) -> None:
    _write(tmp_path, {"app/handler.py": HANDLER, **files})


def _groups(tmp_path: Path, files: dict[str, str]) -> tuple[ContractGroup, ...]:
    _app(tmp_path, files)
    return contract_groups(build_registry(discover(tmp_path), tmp_path))


def _findings(
    tmp_path: Path, app: dict[str, str], registrations: list[tuple[str, str]]
) -> list[Finding]:
    """Grade *app* with one test per ``(scenario, entrypoint)`` registration."""
    tests = PRELUDE + "\n\n".join(
        f'@pytest.mark.preflight_conformance(rule="F016", scenario="{scenario}", '
        f'entrypoint="{entry}")\ndef test_{scenario}_{entry}():\n{ASSERT}'
        for scenario, entry in registrations
    )
    _app(tmp_path, app)
    _write(tmp_path, {"tests/unit/test_preflight.py": tests})
    paths = discover(tmp_path)
    test_paths = [p for p in paths if p.relative_to(tmp_path).parts[0] == "tests"]
    sources = [p for p in paths if p not in test_paths]
    findings = scan(
        build_registry(sources, tmp_path), build_registry(test_paths, tmp_path)
    )
    return [f for f in findings if not f.suppressed]


def _messages(
    tmp_path: Path, app: dict[str, str], registrations: list[tuple[str, str]]
) -> list[str]:
    return [f.message for f in _findings(tmp_path, app, registrations)]


# --- grading ----------------------------------------------------------------


def test_one_registration_covers_every_entrypoint_sharing_its_contract(
    tmp_path: Path,
) -> None:
    messages = _messages(
        tmp_path,
        {"app/connector.py": SHARED_IN_FILE},
        [("healthy", "extract_lineage"), ("mandatory_failure", "extract_metadata")],
    )
    assert messages == []


def test_entrypoints_with_distinct_contracts_each_owe_the_matrix(
    tmp_path: Path,
) -> None:
    messages = _messages(
        tmp_path,
        {"app/connector.py": DISTINCT},
        [("healthy", "extract_lineage"), ("mandatory_failure", "extract_lineage")],
    )
    assert len(messages) == 2
    assert all(
        "for entrypoint extract_metadata is not registered" in m for m in messages
    )


def test_a_shared_contract_missing_a_scenario_is_reported_once(
    tmp_path: Path,
) -> None:
    findings = _findings(
        tmp_path,
        {"app/connector.py": SHARED_IN_FILE},
        [("healthy", "extract_metadata")],
    )
    assert len(findings) == 1
    (finding,) = findings
    assert finding.discriminator == "extract_lineage:mandatory_failure"
    assert (
        "for input contract app.connector:ExtractInput (entrypoints "
        "extract_lineage, extract_metadata;" in finding.message
    )
    assert 'entrypoint="extract_lineage")' in finding.message


def test_a_single_entrypoint_group_keeps_the_per_entrypoint_message(
    tmp_path: Path,
) -> None:
    findings = _findings(tmp_path, {"app/connector.py": DISTINCT}, [])
    assert sorted(f.discriminator or "" for f in findings) == [
        "extract_lineage:healthy",
        "extract_lineage:mandatory_failure",
        "extract_metadata:healthy",
        "extract_metadata:mandatory_failure",
    ]
    assert all("input contract" not in f.message for f in findings)


def test_a_registration_naming_no_declared_entrypoint_still_does_not_count(
    tmp_path: Path,
) -> None:
    """Grouping widens credit within a group, never to a name outside it."""
    messages = _messages(
        tmp_path,
        {"app/connector.py": SHARED_IN_FILE},
        [("healthy", "default"), ("mandatory_failure", "extract_metadata")],
    )
    assert any("not in the F016 matrix" in m for m in messages)
    assert any("healthy for input contract" in m for m in messages)


# --- how contracts resolve --------------------------------------------------


def test_a_contract_imported_into_two_modules_is_one_contract(
    tmp_path: Path,
) -> None:
    groups = _groups(
        tmp_path,
        {
            "app/__init__.py": "",
            "app/contracts.py": (
                "from pydantic import BaseModel\nclass ExtractInput(BaseModel): pass\n"
            ),
            "app/metadata.py": (
                "from application_sdk.app import App, entrypoint\n"
                "from app.contracts import ExtractInput\n"
                "class M(App):\n"
                "    @entrypoint\n"
                "    async def extract_metadata(self, input: ExtractInput): pass\n"
            ),
            "app/lineage.py": (
                "from application_sdk.app import App, entrypoint\n"
                "from .contracts import ExtractInput as Shared\n"
                "class L(App):\n"
                "    @entrypoint\n"
                "    async def extract_lineage(self, input: 'Shared'): pass\n"
            ),
        },
    )
    assert groups == (
        ContractGroup(
            ("extract_lineage", "extract_metadata"), "app.contracts:ExtractInput"
        ),
    )


def test_a_module_level_rebinding_resolves_to_the_class_it_names(
    tmp_path: Path,
) -> None:
    groups = _groups(
        tmp_path,
        {
            "app/connector.py": (
                "from typing import Optional\n"
                "from application_sdk.app import App, entrypoint\n"
                "from pydantic import BaseModel\n"
                "class ExtractInput(BaseModel): pass\n"
                "LineageInput = ExtractInput\n"
                "class C(App):\n"
                "    @entrypoint\n"
                "    async def extract_metadata(self, input: ExtractInput): pass\n"
                "    @entrypoint\n"
                "    async def extract_lineage(self, input: Optional[LineageInput]): pass\n"
            )
        },
    )
    assert [g.entrypoints for g in groups] == [("extract_lineage", "extract_metadata")]


def test_two_same_named_classes_in_different_modules_are_distinct(
    tmp_path: Path,
) -> None:
    """A bare-name match is not a shared contract."""
    model = "from pydantic import BaseModel\nclass Input(BaseModel): pass\n"
    groups = _groups(
        tmp_path,
        {
            "app/__init__.py": "",
            "app/metadata/__init__.py": "",
            "app/metadata/contracts.py": model,
            "app/lineage/__init__.py": "",
            "app/lineage/contracts.py": model,
            "app/connector.py": (
                "from application_sdk.app import App, entrypoint\n"
                "from app.metadata import contracts as meta\n"
                "from app.lineage.contracts import Input\n"
                "class C(App):\n"
                "    @entrypoint\n"
                "    async def extract_metadata(self, input: meta.Input): pass\n"
                "    @entrypoint\n"
                "    async def extract_lineage(self, input: Input): pass\n"
            ),
        },
    )
    assert groups == (
        ContractGroup(("extract_lineage",), "app.lineage.contracts:Input"),
        ContractGroup(("extract_metadata",), "app.metadata.contracts:Input"),
    )


def test_an_sdk_contract_imported_by_name_is_one_contract(tmp_path: Path) -> None:
    groups = _groups(
        tmp_path,
        {
            "app/connector.py": (
                "from application_sdk.app import App, entrypoint\n"
                "from application_sdk.templates.contracts import ExtractionInput\n"
                "class C(App):\n"
                "    @entrypoint\n"
                "    async def extract_metadata(self, input: ExtractionInput): pass\n"
                "    @entrypoint\n"
                "    async def extract_lineage(self, input: ExtractionInput): pass\n"
            )
        },
    )
    assert [g.entrypoints for g in groups] == [("extract_lineage", "extract_metadata")]


@pytest.mark.parametrize(
    "annotation",
    ["", ": Unknown", ": dict[str, str]"],
    ids=["unannotated", "unresolved-name", "not-a-class"],
)
def test_an_unresolved_contract_stands_alone(tmp_path: Path, annotation: str) -> None:
    groups = _groups(
        tmp_path,
        {
            "app/connector.py": (
                "from application_sdk.app import App, entrypoint\n"
                "class C(App):\n"
                "    @entrypoint\n"
                f"    async def extract_metadata(self, input{annotation}): pass\n"
                "    @entrypoint\n"
                f"    async def extract_lineage(self, input{annotation}): pass\n"
            )
        },
    )
    assert groups == (
        ContractGroup(("extract_lineage",)),
        ContractGroup(("extract_metadata",)),
    )


def test_a_name_declared_twice_with_different_contracts_stands_alone(
    tmp_path: Path,
) -> None:
    groups = _groups(
        tmp_path,
        {
            "app/connector.py": (
                "from application_sdk.app import App, entrypoint\n"
                "from pydantic import BaseModel\n"
                "class A(BaseModel): pass\n"
                "class B(BaseModel): pass\n"
                "class One(App):\n"
                "    @entrypoint(name='extract')\n"
                "    async def first(self, input: A): pass\n"
                "    @entrypoint\n"
                "    async def other(self, input: A): pass\n"
                "class Two(App):\n"
                "    @entrypoint(name='extract')\n"
                "    async def second(self, input: B): pass\n"
            )
        },
    )
    assert groups == (
        ContractGroup(("extract",)),
        ContractGroup(("other",), "app.connector:A"),
    )


def test_an_app_with_no_entrypoint_owes_the_matrix_once_for_default(
    tmp_path: Path,
) -> None:
    assert _groups(tmp_path, {}) == (ContractGroup(("default",)),)
